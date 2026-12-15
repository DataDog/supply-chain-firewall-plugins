// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const hookPath = path.join(__dirname, '..', 'src', 'datadog_scfw_pnpm_plugin.cjs');
const pnpmfile = require(hookPath);

const ALLOWED_KEYS = new Set(['hostname', 'cwd', 'executable', 'repository_url']);

const extractAndDecodeScfwToken = (userAgent) => {
  const matches = String(userAgent).match(/(?:^|\s)scfw\/(\S+)/g) || [];
  assert.equal(matches.length, 1, `expected exactly one scfw/<token> segment in ${userAgent}`);
  const encoded = matches[0].trim().slice('scfw/'.length);
  assert.ok(encoded.length > 0);
  assert.equal(/[\r\n]/.test(encoded), false, 'token must not contain line breaks');
  assert.equal(encoded.length % 4, 0, 'token must use padded standard Base64');
  assert.match(encoded, /^[A-Za-z0-9+/]+={0,2}$/, 'token must use standard Base64 alphabet');
  const buf = Buffer.from(encoded, 'base64');
  assert.equal(buf.toString('base64'), encoded, 'token must round-trip strictly as standard Base64');
  return JSON.parse(buf.toString('utf8'));
};

const withEnv = (overrides, fn) => {
  const saved = new Map();
  for (const [key, val] of Object.entries(overrides)) {
    saved.set(key, process.env[key]);
    if (val === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = val;
    }
  }
  try {
    return fn();
  } finally {
    for (const [key, val] of saved.entries()) {
      if (val === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = val;
      }
    }
  }
};

const makeFakeBin = (t, stubs) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'scfw-pnpm-bin-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  for (const [name, scriptBody] of Object.entries(stubs)) {
    fs.writeFileSync(path.join(dir, name), scriptBody, { mode: 0o755 });
  }
  return dir;
};

const makeTempDir = (t, prefix) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
};

test('exports valid pnpmfile hooks.updateConfig and omits sealing, _password, and /npm-proxy/', () => {
  assert.equal(typeof pnpmfile.hooks.updateConfig, 'function');
  const source = fs.readFileSync(hookPath, 'utf8');
  assert.equal(/SEAL_SOURCE|hkdf|aes-256-gcm/i.test(source), false, 'must not include sealing code');
  assert.equal(source.includes('_password'), false, 'must not reference legacy _password');
  assert.equal(source.includes('/npm-proxy/'), false, 'must not reference /npm-proxy/');
});

test('triggers on _authToken in authConfig and rawConfig (with or without trailing slash)', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-auth-');
  const fakeBin = makeFakeBin(t, {
    git: '#!/bin/sh\nprintf "https://github.com/DataDog/scfw-demo.git\n"\n',
  });

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const configs = [
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0 npm/? node/v24.0.0',
        authConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm/:_authToken': 'ddpat_secret' },
      },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        authConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm:_authToken': 'ddpat_secret' },
      },
      {
        dir: workDir,
        rawConfig: { '//api.datadoghq.eu/api/v2/scfw/registry/npm/:_authToken': 'ddpat_secret' },
      },
    ];

    for (const cfg of configs) {
      const updated = pnpmfile.hooks.updateConfig(cfg);
      assert.equal(updated, cfg);
      const payload = extractAndDecodeScfwToken(updated.userAgent);
      for (const key of Object.keys(payload)) {
        assert.ok(ALLOWED_KEYS.has(key), `unexpected metadata key: ${key}`);
      }
      assert.equal(payload.hostname, os.hostname());
      assert.equal(payload.cwd, workDir);
      assert.equal(payload.executable, process.argv[1]);
      assert.equal(payload.repository_url, 'https://github.com/DataDog/scfw-demo.git');
      assert.equal('command' in payload, false, 'must not emit unsupported command key');
    }
    assert.ok(configs[2].userAgent.startsWith('pnpm scfw/'), 'defaults missing userAgent to pnpm');
  });
});

test('triggers on SCFW registry and registries config', (t) => {
  const parent = makeTempDir(t, 'scfw-pnpm-reg-');
  const workDir = path.join(parent, 'workspace café');
  fs.mkdirSync(workDir);
  const fakeBin = makeFakeBin(t, {
    git: '#!/bin/sh\nexit 1\n',
  });

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const viaRegistry = pnpmfile.hooks.updateConfig({
      dir: workDir,
      userAgent: 'pnpm/11.0.0',
      registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
    });
    const payload1 = extractAndDecodeScfwToken(viaRegistry.userAgent);
    assert.equal(payload1.cwd, workDir);
    assert.equal(payload1.executable, process.argv[1]);
    assert.equal('repository_url' in payload1, false, 'omits repository_url when git fails');

    const savedArgv1 = process.argv[1];
    process.argv[1] = '';
    try {
      const viaFallback = pnpmfile.hooks.updateConfig({
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
      });
      assert.equal(extractAndDecodeScfwToken(viaFallback.userAgent).executable, process.execPath);
    } finally {
      process.argv[1] = savedArgv1;
    }

    const viaRegistries = pnpmfile.hooks.updateConfig({
      dir: workDir,
      userAgent: 'pnpm/11.0.0',
      registries: {
        default: 'https://registry.npmjs.org/',
        '@internal': 'https://api.datadoghq.com/api/v2/scfw/registry/npm',
      },
    });
    const payload2 = extractAndDecodeScfwToken(viaRegistries.userAgent);
    assert.equal(payload2.cwd, workDir);

    const viaRegistriesByScope = pnpmfile.hooks.updateConfig({
      dir: workDir,
      userAgent: 'pnpm/11.23.0',
      registry: 'https://registry.npmjs.org/',
      registriesByScope: {
        '@internal': 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
      },
    });
    const payload3 = extractAndDecodeScfwToken(viaRegistriesByScope.userAgent);
    assert.equal(payload3.cwd, workDir);
  });
});

test('replaces existing scfw/<token> segment idempotently', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-idem-');
  const fakeBin = makeFakeBin(t, {
    git: '#!/bin/sh\nexit 1\n',
  });

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const cfg = {
      dir: workDir,
      userAgent: 'pnpm/11.0.0 scfw/OLDTOKEN== node/v24.0.0',
      registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
    };
    pnpmfile.hooks.updateConfig(cfg);
    const first = cfg.userAgent;
    assert.equal(first.includes('OLDTOKEN'), false);
    assert.ok(first.startsWith('pnpm/11.0.0 node/v24.0.0 scfw/'));

    pnpmfile.hooks.updateConfig(cfg);
    assert.equal(cfg.userAgent, first, 'repeated updateConfig calls are idempotent');
  });
});

test('ignores unrelated registries, empty _authToken, legacy _password, and /npm-proxy/', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-ignore-');
  const fakeBin = makeFakeBin(t, {
    git: '#!/bin/sh\nexit 1\n',
  });

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const cases = [
      { dir: workDir, userAgent: 'pnpm/11.0.0', registry: 'https://registry.npmjs.org/' },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        authConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm/:_authToken': '   ' },
      },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        authConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm/:_password': 'c2VjcmV0' },
      },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        authConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm-proxy/:_authToken': 'ddpat_secret' },
      },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm-proxy/',
      },
      {
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        registry: 'http://api.datadoghq.com/api/v2/scfw/registry/npm/',
      },
    ];

    for (const cfg of cases) {
      const updated = pnpmfile.hooks.updateConfig(cfg);
      assert.equal(updated.userAgent, 'pnpm/11.0.0');
    }
  });
});

test('honors SCFW_CONTEXT=off and null/undefined config', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-off-');
  const fakeBin = makeFakeBin(t, { git: '#!/bin/sh\nexit 1\n' });

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: 'off', SCFW_REGISTRY_URL: undefined }, () => {
    const cfg = {
      dir: workDir,
      userAgent: 'pnpm/11.0.0',
      registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
    };
    const updated = pnpmfile.hooks.updateConfig(cfg);
    assert.equal(updated.userAgent, 'pnpm/11.0.0');
    assert.equal(pnpmfile.hooks.updateConfig(null), null);
    assert.equal(pnpmfile.hooks.updateConfig(undefined), undefined);
  });
});

test('matches :_authToken keys case-insensitively', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-case-');
  const fakeBin = makeFakeBin(t, { git: '#!/bin/sh\nexit 1\n' });
  const token = 'ddpat_ci_pnpm_secret';

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    // Defensive case-insensitive suffix match for normalized lowercase :_authtoken keys.
    const updated = pnpmfile.hooks.updateConfig({
      dir: workDir,
      userAgent: 'pnpm/11.0.0',
      registry: 'https://registry.npmjs.org/',
      rawConfig: { '//api.datadoghq.com/api/v2/scfw/registry/npm/:_authtoken': token },
    });
    const payload = extractAndDecodeScfwToken(updated.userAgent);
    assert.equal(payload.cwd, workDir);
    assert.equal(updated.userAgent.includes(token), false, 'must not leak token into User-Agent');
  });
});

test('supports SCFW_REGISTRY_URL override', (t) => {
  const workDir = makeTempDir(t, 'scfw-pnpm-override-');
  const fakeBin = makeFakeBin(t, { git: '#!/bin/sh\nexit 1\n' });

  withEnv(
    {
      PATH: fakeBin,
      SCFW_CONTEXT: undefined,
      SCFW_REGISTRY_URL: 'https://staging.example.test/custom/npm/',
    },
    () => {
      const matching = pnpmfile.hooks.updateConfig({
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        authConfig: { '//staging.example.test/custom/npm/:_authToken': 'ddpat_secret' },
      });
      assert.equal(extractAndDecodeScfwToken(matching.userAgent).cwd, workDir);

      const nonMatching = pnpmfile.hooks.updateConfig({
        dir: workDir,
        userAgent: 'pnpm/11.0.0',
        registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
      });
      assert.equal(nonMatching.userAgent, 'pnpm/11.0.0');
    },
  );
});

test('sanitizes repository_url credentials, query strings, fragments, and unsupported schemes', (t) => {
  const casesPath = path.join(__dirname, '..', '..', 'sanitize_repository_url_cases.json');
  const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
  assert.ok(cases.length > 0);
  const fakeBin = makeFakeBin(t, {
    git: '#!/bin/sh\nprintf "%s\n" "$SCFW_TEST_REMOTE"\n',
  });

  for (const tc of cases) {
    const workDir = makeTempDir(t, 'scfw-pnpm-repo-');
    withEnv(
      {
        PATH: fakeBin,
        SCFW_CONTEXT: undefined,
        SCFW_REGISTRY_URL: undefined,
        SCFW_TEST_REMOTE: tc.input,
      },
      () => {
        const cfg = {
          dir: workDir,
          userAgent: 'pnpm/11.0.0',
          registry: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/',
        };
        pnpmfile.hooks.updateConfig(cfg);
        const payload = extractAndDecodeScfwToken(cfg.userAgent);
        if (!tc.expected) {
          assert.equal('repository_url' in payload, false, `${tc.name}: expected omission for ${tc.input}`);
        } else {
          assert.equal(payload.repository_url, tc.expected, tc.name);
        }
        if (tc.secret) {
          assert.equal(cfg.userAgent.includes(tc.secret), false, tc.name);
          assert.equal(JSON.stringify(payload).includes(tc.secret), false, tc.name);
        }
      },
    );
  }
});
