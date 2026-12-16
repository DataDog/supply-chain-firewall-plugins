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
const vm = require('node:vm');

const pluginPath = path.join(__dirname, '..', 'src', 'datadog_scfw_yarn_plugin.cjs');
const plugin = require(pluginPath);

const ALLOWED_KEYS = new Set(['hostname', 'cwd', 'executable', 'repository_url']);

const decodeStrictBase64Json = (value) => {
  assert.equal(typeof value, 'string');
  assert.ok(value.length > 0, 'X-SCFW must be non-empty');
  assert.equal(/[\r\n]/.test(value), false, 'X-SCFW must not contain line breaks');
  assert.equal(value.length % 4, 0, 'X-SCFW must use padded standard Base64');
  assert.match(value, /^[A-Za-z0-9+/]+={0,2}$/, 'X-SCFW must use standard Base64 alphabet');
  const buf = Buffer.from(value, 'base64');
  assert.equal(buf.toString('base64'), value, 'X-SCFW must round-trip strictly as standard Base64');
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

const makeFakeBin = (t, scriptBody) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'scfw-yarn-bin-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const gitPath = path.join(dir, 'git');
  fs.writeFileSync(gitPath, scriptBody, { mode: 0o755 });
  return dir;
};

const makeTempDir = (t, prefix) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
};

test('exports valid Yarn Berry plugin shape and omits sealing and /npm-proxy/', () => {
  assert.equal(plugin.name, 'datadog_scfw_yarn_plugin');
  assert.equal(typeof plugin.factory, 'function');
  const instance = plugin.factory(require);
  assert.equal(typeof instance.hooks.wrapNetworkRequest, 'function');

  const source = fs.readFileSync(pluginPath, 'utf8');
  assert.equal(/SEAL_SOURCE|hkdf|aes-256-gcm/i.test(source), false, 'must not include sealing code');
  assert.equal(source.includes('/npm-proxy/'), false, 'must not reference /npm-proxy/');
});

test('evaluates cleanly in a Yarn-like VM sandbox without top-level require', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-vm-');
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nprintf "https://github.com/DataDog/vm-repo.git\n"\n');
  const source = fs.readFileSync(pluginPath, 'utf8');
  const sandbox = { module: { exports: {} }, exports: {}, Buffer, URL, process };
  vm.runInNewContext(source, sandbox, { filename: pluginPath });

  const loaded = sandbox.module.exports;
  assert.equal(loaded.name, 'datadog_scfw_yarn_plugin');
  assert.equal(typeof loaded.factory, 'function');

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = loaded.factory(require);
    const extra = {
      target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
      headers: { Authorization: 'Bearer ddpat_vm' },
      configuration: { startingCwd: workDir },
    };
    hooks.wrapNetworkRequest(() => {}, extra);
    const payload = decodeStrictBase64Json(extra.headers['X-SCFW']);
    assert.equal(payload.cwd, workDir);
    assert.equal(payload.repository_url, 'https://github.com/DataDog/vm-repo.git');
  });
});

test('attaches plain standard Base64 JSON in X-SCFW for Bearer requests to SCFW npm registry', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-proj-');
  const countFile = path.join(workDir, 'git-calls');
  const fakeBin = makeFakeBin(
    t,
    `#!/bin/sh
echo 1 >> ${JSON.stringify(countFile)}
printf 'git@github.com:DataDog/example-repo.git\n'
`,
  );

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = plugin.factory(require);
    const originalHeaders = { Authorization: 'Bearer ddpat_abc123' };
    // Yarn 3's executor closes over the original headers object reference.
    const executor = () => ({ ...originalHeaders });
    const extra = {
      target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash/-/lodash-4.17.21.tgz',
      headers: originalHeaders,
      configuration: { startingCwd: workDir },
    };

    const returned = hooks.wrapNetworkRequest(executor, extra);
    assert.equal(returned, executor);
    const sentHeaders = returned();
    assert.equal(sentHeaders['X-SCFW'], extra.headers['X-SCFW'], 'executor must observe X-SCFW on original headers');

    const payload = decodeStrictBase64Json(sentHeaders['X-SCFW']);
    for (const key of Object.keys(payload)) {
      assert.ok(ALLOWED_KEYS.has(key), `unexpected metadata key: ${key}`);
    }
    assert.equal(payload.hostname, os.hostname());
    assert.equal(payload.cwd, workDir);
    assert.equal(payload.executable, process.argv[1]);
    assert.equal(payload.repository_url, 'ssh://github.com/DataDog/example-repo.git');
    assert.equal('command' in payload, false, 'must not emit unsupported command key');
    assert.equal(sentHeaders['X-SCFW'].includes('ddpat_abc123'), false, 'must not leak token into X-SCFW');
    assert.equal(JSON.stringify(payload).includes('ddpat_abc123'), false, 'must not leak token into metadata JSON');

    // Second request in the same cwd uses the cached header without re-spawning git.
    const extra2 = {
      target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/react',
      headers: { authorization: 'bearer ddpat_abc123' },
      configuration: { startingCwd: workDir },
    };
    hooks.wrapNetworkRequest(executor, extra2);
    assert.equal(extra2.headers['X-SCFW'], extra.headers['X-SCFW']);

    const calls = fs.readFileSync(countFile, 'utf8').trim().split('\n').filter(Boolean);
    assert.equal(calls.length, 1, 'git remote discovery must be cached per cwd');
  });
});

test('encodes spaces and non-ASCII cwd paths cleanly as UTF-8 Base64 JSON', (t) => {
  const parent = makeTempDir(t, 'scfw-yarn-utf8-');
  const workDir = path.join(parent, 'my project café');
  fs.mkdirSync(workDir);
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nexit 1\n');

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = plugin.factory(require);
    const extra = {
      target: 'https://api.datadoghq.eu/api/v2/scfw/registry/npm/@scope%2fpkg',
      headers: { Authorization: 'Bearer token-value' },
      configuration: { startingCwd: workDir },
    };
    hooks.wrapNetworkRequest(() => {}, extra);
    const payload = decodeStrictBase64Json(extra.headers['X-SCFW']);
    assert.equal(payload.cwd, workDir);
    assert.equal('repository_url' in payload, false, 'omits repository_url when git fails');
  });
});

test('skips missing auth, Basic auth, and empty Bearer credentials', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-auth-');
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nexit 1\n');

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = plugin.factory(require);
    const cases = [
      {},
      { Authorization: 'Basic dXNlcjpwYXNz' },
      { Authorization: 'Bearer   ' },
      { Authorization: 'Bearer' },
    ];
    for (const headers of cases) {
      const extra = {
        target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
        headers,
        configuration: { startingCwd: workDir },
      };
      hooks.wrapNetworkRequest(() => {}, extra);
      assert.equal(extra.headers['X-SCFW'], undefined);
    }
  });
});

test('skips non-SCFW hosts, http URLs, and legacy /npm-proxy/ endpoints', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-targets-');
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nexit 1\n');

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: undefined, SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = plugin.factory(require);
    const targets = [
      'https://registry.npmjs.org/lodash',
      'https://registry.yarnpkg.com/lodash',
      'http://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
      'https://api.datadoghq.com/api/v2/scfw/registry/npm-proxy/lodash',
      'not-a-valid-url',
    ];
    for (const target of targets) {
      const extra = {
        target,
        headers: { Authorization: 'Bearer ddpat_abc123' },
        configuration: { startingCwd: workDir },
      };
      hooks.wrapNetworkRequest(() => {}, extra);
      assert.equal(extra.headers['X-SCFW'], undefined, `expected no X-SCFW for ${target}`);
    }
  });
});

test('honors SCFW_CONTEXT=off', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-off-');
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nexit 1\n');

  withEnv({ PATH: fakeBin, SCFW_CONTEXT: 'off', SCFW_REGISTRY_URL: undefined }, () => {
    const { hooks } = plugin.factory(require);
    const extra = {
      target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
      headers: { Authorization: 'Bearer ddpat_abc123' },
      configuration: { startingCwd: workDir },
    };
    hooks.wrapNetworkRequest(() => {}, extra);
    assert.equal(extra.headers['X-SCFW'], undefined);
  });
});

test('supports SCFW_REGISTRY_URL override', (t) => {
  const workDir = makeTempDir(t, 'scfw-yarn-override-');
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nexit 1\n');

  withEnv(
    {
      PATH: fakeBin,
      SCFW_CONTEXT: undefined,
      SCFW_REGISTRY_URL: 'https://staging.example.test/custom/npm/',
    },
    () => {
      const { hooks } = plugin.factory(require);
      const matching = {
        target: 'https://staging.example.test/custom/npm/lodash',
        headers: { Authorization: 'Bearer ddpat_abc123' },
        configuration: { startingCwd: workDir },
      };
      hooks.wrapNetworkRequest(() => {}, matching);
      assert.ok(decodeStrictBase64Json(matching.headers['X-SCFW']).cwd === workDir);

      const nonMatching = {
        target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
        headers: { Authorization: 'Bearer ddpat_abc123' },
        configuration: { startingCwd: workDir },
      };
      hooks.wrapNetworkRequest(() => {}, nonMatching);
      assert.equal(nonMatching.headers['X-SCFW'], undefined);
    },
  );
});

test('sanitizes repository_url credentials, query strings, fragments, and unsupported schemes', (t) => {
  const casesPath = path.join(__dirname, '..', '..', 'sanitize_repository_url_cases.json');
  const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
  assert.ok(cases.length > 0);
  const fakeBin = makeFakeBin(t, '#!/bin/sh\nprintf "%s\n" "$SCFW_TEST_REMOTE"\n');

  for (const tc of cases) {
    const workDir = makeTempDir(t, 'scfw-yarn-repo-');
    withEnv(
      {
        PATH: fakeBin,
        SCFW_CONTEXT: undefined,
        SCFW_REGISTRY_URL: undefined,
        SCFW_TEST_REMOTE: tc.input,
      },
      () => {
        const { hooks } = plugin.factory(require);
        const extra = {
          target: 'https://api.datadoghq.com/api/v2/scfw/registry/npm/lodash',
          headers: { Authorization: 'Bearer ddpat_abc123' },
          configuration: { startingCwd: workDir },
        };
        hooks.wrapNetworkRequest(() => {}, extra);
        const rawHeader = extra.headers['X-SCFW'];
        const payload = decodeStrictBase64Json(rawHeader);
        if (!tc.expected) {
          assert.equal('repository_url' in payload, false, `${tc.name}: expected omission for ${tc.input}`);
        } else {
          assert.equal(payload.repository_url, tc.expected, tc.name);
        }
        if (tc.secret) {
          assert.equal(rawHeader.includes(tc.secret), false, tc.name);
          assert.equal(JSON.stringify(payload).includes(tc.secret), false, tc.name);
        }
      },
    );
  }
});
