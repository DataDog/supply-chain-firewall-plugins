// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const pluginModule = require('../src/plugin-datadog-scfw.cjs');

test('exports Yarn Berry plugin metadata and pass-through wrapNetworkRequest hook', () => {
  assert.equal(pluginModule.name, 'plugin-datadog-scfw');
  assert.equal(typeof pluginModule.factory, 'function');

  const plugin = pluginModule.factory();
  assert.equal(typeof plugin.hooks.wrapNetworkRequest, 'function');

  const executor = async () => 'ok';
  assert.equal(plugin.hooks.wrapNetworkRequest(executor), executor);
});
