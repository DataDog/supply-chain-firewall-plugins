# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

import unittest

from poetry.console.application import Application
from poetry.plugins.application_plugin import ApplicationPlugin
from poetry.plugins.plugin_manager import PluginManager

import datadog_scfw_poetry


class PluginTests(unittest.TestCase):
    def test_version(self) -> None:
        self.assertEqual(datadog_scfw_poetry.__version__, "0.0.1")

    def test_is_application_plugin(self) -> None:
        self.assertTrue(issubclass(datadog_scfw_poetry.Plugin, ApplicationPlugin))

    def test_loaded_and_activated_by_poetry_plugin_manager(self) -> None:
        manager = PluginManager(ApplicationPlugin.group)
        entry_point_names = [ep.name for ep in manager.get_plugin_entry_points()]
        self.assertIn(
            "datadog-scfw",
            entry_point_names,
            "datadog-scfw entry point not found; install the built wheel or package first",
        )

        manager.load_plugins()
        loaded = [p for p in manager._plugins if isinstance(p, datadog_scfw_poetry.Plugin)]
        self.assertEqual(len(loaded), 1)

        manager.activate(Application())


if __name__ == "__main__":
    unittest.main()
