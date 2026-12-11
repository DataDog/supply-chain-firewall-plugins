# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import datadog_scfw_poetry


class PluginTests(unittest.TestCase):
    def test_version(self) -> None:
        self.assertEqual(datadog_scfw_poetry.__version__, "0.0.1")

    def test_activate_noop(self) -> None:
        plugin = datadog_scfw_poetry.Plugin()
        self.assertIsNone(plugin.activate(object()))


if __name__ == "__main__":
    unittest.main()
