// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

// Datadog Supply-Chain Firewall: adds this machine's hostname, working
// directory, executable, and repository origin to pnpm's User-Agent when
// configured for the Supply-Chain Firewall npm registry.
'use strict';

const { execFileSync } = require('child_process');
const os = require('os');

const SCFW_NPM_PREFIX = '/api/v2/scfw/registry/npm';
const AUTH_TOKEN_SUFFIX = ':_authtoken';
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

const configuredRegistry = () => (process.env.SCFW_REGISTRY_URL || '').trim().replace(/\/+$/, '');

const isScfwNpmUrl = (rawUrl) => {
  const raw = String(rawUrl || '').trim();
  if (!raw) {
    return false;
  }
  const configured = configuredRegistry();
  if (configured) {
    const normalized = raw.replace(/\/+$/, '');
    return normalized === configured || normalized.startsWith(configured + '/');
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

const isScfwAuthTokenKey = (key) => {
  if (!key.toLowerCase().endsWith(AUTH_TOKEN_SUFFIX)) {
    return false;
  }
  const prefix = key.slice(0, -AUTH_TOKEN_SUFFIX.length);
  if (!prefix.startsWith('//')) {
    return false;
  }
  const configured = configuredRegistry();
  if (configured) {
    try {
      const parsed = new URL(configured);
      const expected = ('//' + parsed.host + parsed.pathname).replace(/\/+$/, '');
      const actual = prefix.replace(/\/+$/, '');
      return actual === expected || actual.startsWith(expected + '/');
    } catch {
      return false;
    }
  }
  return isScfwNpmUrl('https:' + prefix);
};

const hasScfwAuthToken = (entries) => {
  if (!entries || typeof entries !== 'object') {
    return false;
  }
  for (const [key, value] of Object.entries(entries)) {
    if (isScfwAuthTokenKey(key) && typeof value === 'string' && value.trim().length > 0) {
      return true;
    }
  }
  return false;
};

const hasScfwConfig = (config) => {
  if (hasScfwAuthToken(config.authConfig) || hasScfwAuthToken(config.rawConfig)) {
    return true;
  }
  if (typeof config.registry === 'string' && isScfwNpmUrl(config.registry)) {
    return true;
  }
  for (const registries of [config.registriesByScope, config.registries]) {
    if (registries && typeof registries === 'object') {
      for (const value of Object.values(registries)) {
        if (typeof value === 'string' && isScfwNpmUrl(value)) {
          return true;
        }
      }
    }
  }
  return false;
};

const run = (file, args) => {
  try {
    return execFileSync(file, args, {
      encoding: 'utf8',
      timeout: 1000,
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trim();
  } catch {
    return '';
  }
};

const encodeContext = (cwd) => {
  const context = {};
  const hostname = os.hostname();
  if (hostname) {
    context.hostname = hostname;
  }
  if (cwd) {
    context.cwd = cwd;
  }
  const executable = process.argv[1] || process.execPath || '';
  if (executable) {
    context.executable = executable;
  }
  const repo = sanitizeRepositoryUrl(run('git', ['-C', cwd, 'config', '--get', 'remote.origin.url']));
  if (repo) {
    context.repository_url = repo;
  }
  if (Object.keys(context).length === 0) {
    return '';
  }
  return Buffer.from(JSON.stringify(context), 'utf8').toString('base64');
};

module.exports = {
  hooks: {
    updateConfig(config) {
      if (!config || process.env.SCFW_CONTEXT === 'off' || !hasScfwConfig(config)) {
        return config;
      }
      const cwd = String(config.dir || process.cwd());
      const encoded = encodeContext(cwd);
      if (!encoded) {
        return config;
      }
      const base =
        String(config.userAgent || 'pnpm')
          .replace(/(?:^|\s+)scfw\/\S+/g, '')
          .trim() || 'pnpm';
      config.userAgent = base + ' scfw/' + encoded;
      return config;
    },
  },
};
