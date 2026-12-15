# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

"""Datadog Supply Chain Firewall Registry plugin for Poetry."""

from poetry.plugins.application_plugin import ApplicationPlugin

__version__ = "0.0.1"


class Plugin(ApplicationPlugin):
    """Minimal Poetry application plugin scaffold for Datadog SCFW Registry."""

    def activate(self, application) -> None:
        """Activate the plugin against the Poetry application instance."""
        return None
