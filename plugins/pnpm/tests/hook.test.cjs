// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const hookModule = require('../src/pnpm-scfw-context.cjs');

test('exports pass-through updateConfig hook', () => {
  assert.equal(typeof hookModule.hooks.updateConfig, 'function');

  const config = { registry: 'https://registry.npmjs.org/' };
  assert.equal(hookModule.hooks.updateConfig(config), config);
});
