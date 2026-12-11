// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

'use strict';

module.exports = {
  name: 'plugin-datadog-scfw',
  factory: () => ({
    hooks: {
      wrapNetworkRequest(executor) {
        return executor;
      },
    },
  }),
};
