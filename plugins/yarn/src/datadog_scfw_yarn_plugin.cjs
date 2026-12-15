// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

// Datadog Supply-Chain Firewall: adds this machine's hostname, working
// directory, executable, and repository origin to Yarn 3.2+ (Berry) requests
// sent to the Supply-Chain Firewall npm registry.
'use strict';

const SCFW_NPM_PREFIX = '/api/v2/scfw/registry/npm';
const ALLOWED_REPO_SCHEMES = new Set(['http:', 'https:', 'ssh:', 'git:']);
const SCHEME_PREFIX_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//;
const SCP_REMOTE_RE = /^([^/?#@]+@)?(\[[0-9a-fA-F:]+\]|[^/:?#@]+):(.+)$/;

const sanitizeRepositoryUrl = (rawUrl) => {
  const raw = String(rawUrl || '').trim();
  if (!raw) {
    return '';
  }
  if (SCHEME_PREFIX_RE.test(raw)) {
    try {
      const parsed = new URL(raw);
      if (!ALLOWED_REPO_SCHEMES.has(parsed.protocol) || !parsed.hostname) {
        return '';
      }
      let host = parsed.host;
      if (!parsed.port) {
        const authority = raw.slice(raw.indexOf('://') + 3).split(/[/?#\\]/, 1)[0];
        const rawHost = authority.slice(authority.lastIndexOf('@') + 1);
        const explicitPort = /:(\d+)$/.exec(rawHost);
        if (explicitPort) {
          host = `${host}:${Number(explicitPort[1])}`;
        }
      }
      return `${parsed.protocol}//${host}${parsed.pathname}`;
    } catch {
      return '';
    }
  }
  const withoutQuery = raw.split(/[?#]/, 1)[0];
  const match = SCP_REMOTE_RE.exec(withoutQuery);
  if (!match || (!match[1] && !/[.:]/.test(match[2]))) {
    return '';
  }
  const repoPath = match[3].replace(/^\/+/, '');
  if (!repoPath) {
    return '';
  }
  return `ssh://${match[2]}/${repoPath}`;
};

const isScfwTarget = (target) => {
  const configured = (process.env.SCFW_REGISTRY_URL || '').trim().replace(/\/+$/, '');
  const raw = String(target || '');
  if (configured) {
    return raw === configured || raw.startsWith(configured + '/') || raw.startsWith(configured + '?');
  }
  try {
    const parsed = new URL(raw);
    return (
      parsed.protocol === 'https:' &&
      (parsed.pathname === SCFW_NPM_PREFIX || parsed.pathname.startsWith(SCFW_NPM_PREFIX + '/'))
    );
  } catch {
    return false;
  }
};

const hasBearerAuth = (headers) => {
  const auth = Object.entries(headers || {}).find(([name]) => name.toLowerCase() === 'authorization');
  if (!auth) {
    return false;
  }
  return /^Bearer\s+\S+$/i.test(String(auth[1]).trim());
};

const repository = (cwd, execFileSync) => {
  try {
    return sanitizeRepositoryUrl(
      execFileSync('git', ['-C', cwd, 'config', '--get', 'remote.origin.url'], {
        encoding: 'utf8',
        timeout: 1000,
        stdio: ['ignore', 'pipe', 'ignore'],
      }),
    );
  } catch {
    return '';
  }
};

const encodeContext = (cwd, execFileSync, os) => {
  const context = {};
  const hostname = os.hostname();
  if (hostname) {
    context.hostname = hostname;
  }
  if (cwd) {
    context.cwd = cwd;
  }
  const executable = process.argv[1] || '';
  if (executable) {
    context.executable = executable;
  }
  const repo = repository(cwd, execFileSync);
  if (repo) {
    context.repository_url = repo;
  }
  if (Object.keys(context).length === 0) {
    return '';
  }
  return Buffer.from(JSON.stringify(context), 'utf8').toString('base64');
};

module.exports = {
  name: 'datadog_scfw_yarn_plugin',
  factory: (require) => {
    // Yarn Berry evaluates plugins in a VM without a top-level require; load Node built-ins via its injected loader.
    const { execFileSync } = require('child_process');
    const os = require('os');
    const cache = new Map();
    return {
      hooks: {
        wrapNetworkRequest(executor, extra) {
          if (process.env.SCFW_CONTEXT === 'off' || !extra || !isScfwTarget(extra.target)) {
            return executor;
          }
          if (!hasBearerAuth(extra.headers)) {
            return executor;
          }
          const cwd = String((extra.configuration && extra.configuration.startingCwd) || process.cwd());
          let encoded = cache.get(cwd);
          if (encoded === undefined) {
            encoded = encodeContext(cwd, execFileSync, os);
            cache.set(cwd, encoded);
          }
          if (encoded) {
            extra.headers['X-SCFW'] = encoded;
          }
          return executor;
        },
      },
    };
  },
};
