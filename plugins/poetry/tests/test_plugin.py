# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import base64
import importlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import types
from typing import Any
from contextlib import contextmanager
import unittest
from unittest import mock

import requests

ALLOWED_KEYS = {"hostname", "cwd", "executable", "repository_url"}
_MISSING = object()
_SHARED_SANITIZE_CASES = json.loads(
    (Path(__file__).resolve().parent.parent.parent / "sanitize_repository_url_cases.json").read_text(encoding="utf-8")
)


def _decode_strict_base64_json(value: str) -> dict[str, str]:
    assert value
    assert "\r" not in value and "\n" not in value
    assert len(value) % 4 == 0
    raw = base64.b64decode(value, validate=True)
    assert base64.b64encode(raw).decode("ascii") == value
    return json.loads(raw.decode("utf-8"))


class _StubApplicationPlugin:
    pass


class _StubCommand:
    def __init__(self, poetry: Any = None, *, no_project: bool = False) -> None:
        self._poetry = poetry
        self._no_project = no_project

    @property
    def poetry(self) -> Any:
        if self._no_project:
            raise RuntimeError("not in a poetry project")
        return self._poetry


class _StubSelfCommand(_StubCommand):
    pass


class _StubPublishCommand(_StubCommand):
    pass


class _StubPackage:
    def __init__(self) -> None:
        self._source_type: str | None = "legacy"
        self._source_url: str | None = "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/"
        self._source_reference: str | None = "PyPI"


class _StubLegacyRepository:
    def __init__(self, name: str, url: str, config: Any = None, *, disable_cache: bool = False) -> None:
        self.name = name
        self.url = url
        self.config = config
        self._disable_cache = disable_cache

    def package(self, *args: Any, **kwargs: Any) -> _StubPackage:
        return _StubPackage()

    def _package(self, *args: Any, **kwargs: Any) -> _StubPackage:
        return _StubPackage()


class _FakeConfig:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.merged: list[dict[str, Any]] = []
        self._data: dict[str, Any] = initial or {}

    def get(self, key: str, default: Any = None) -> Any:
        # Match Poetry < 2.4, where Config.get only accepts dotted strings (calling key.split(".")).
        parts = key.split(".")
        cur: Any = self._data
        for part in parts:
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def merge(self, data: dict[str, Any]) -> None:
        self.merged.append(data)
        for section, values in data.items():
            if isinstance(values, dict):
                self._data.setdefault(section, {}).update(values)
            else:
                self._data[section] = values


class _StubRepo:
    def __init__(self, name: str, *, disable_cache: bool = False) -> None:
        self.name = name
        self._disable_cache = disable_cache


class _FakePool:
    def __init__(self, repositories: dict[str, tuple[Any, str]] | None = None) -> None:
        self.repositories: dict[str, tuple[Any, str]] = dict(repositories or {})
        self.removed: list[str] = []

    @property
    def all_repositories(self) -> list[Any]:
        return [repo for repo, _ in self.repositories.values()]

    def has_repository(self, name: str) -> bool:
        return name.lower() in self.repositories

    def repository(self, name: str) -> Any:
        return self.repositories[name.lower()][0]

    def get_priority(self, name: str) -> str:
        return self.repositories[name.lower()][1]

    def remove_repository(self, name: str) -> None:
        self.removed.append(name.lower())
        del self.repositories[name.lower()]

    def add_repository(self, repo: Any, priority: str = "primary") -> None:
        self.repositories[repo.name.lower()] = (repo, priority)


class _FakePoetry:
    def __init__(
        self,
        has_pypi: bool = True,
        priority: str = "primary",
        *,
        disable_cache: bool = False,
        extra_repos: list[tuple[str, str]] | None = None,
    ) -> None:
        self.config = _FakeConfig()
        repos: dict[str, tuple[Any, str]] = {}
        if has_pypi:
            repos["pypi"] = (_StubRepo("PyPI", disable_cache=disable_cache), priority)
        for name, repo_priority in extra_repos or []:
            repos[name.lower()] = (_StubRepo(name), repo_priority)
        self.pool = _FakePool(repos)


class _FakeIO:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def write_error_line(self, line: str) -> None:
        self.errors.append(line)


class _FakeDispatcher:
    def __init__(self) -> None:
        self.listeners: list[tuple[str, Any]] = []

    def add_listener(self, event_name: str, listener: Any) -> None:
        self.listeners.append((event_name, listener))


def _write_token(tmp_path: Path, token: str = "ddpat_token123") -> Path:
    cfg_dir = tmp_path / ".config" / "datadog-scfw"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    token_file = cfg_dir / "poetry-token"
    token_file.write_text(token + "\n", encoding="utf-8")
    return token_file


def _make_fake_git(tmp_path: Path, output: str, exit_code: int = 0) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    git_script = bin_dir / "git"
    if exit_code == 0:
        git_script.write_text(f"#!/bin/sh\nprintf '%s\\n' {output!r}\n", encoding="utf-8")
    else:
        git_script.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
    git_script.chmod(0o755)
    return str(bin_dir)


class PluginIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        from poetry.repositories.repository_pool import RepositoryPool

        self._orig_env = os.environ.copy()
        self._orig_send = requests.Session.send
        self._orig_add_repository = RepositoryPool.add_repository

    def tearDown(self) -> None:
        from poetry.repositories.repository_pool import RepositoryPool
        import datadog_scfw_poetry_plugin

        os.environ.clear()
        os.environ.update(self._orig_env)
        requests.Session.send = self._orig_send  # type: ignore[method-assign]
        RepositoryPool.add_repository = self._orig_add_repository  # type: ignore[method-assign]
        datadog_scfw_poetry_plugin._ORIGINAL_SESSION_SEND = None
        datadog_scfw_poetry_plugin._HOOK_STATE["registry"] = None
        datadog_scfw_poetry_plugin._HOOK_STATE["header"] = None
        datadog_scfw_poetry_plugin._HOOK_STATE["auth"] = None
        datadog_scfw_poetry_plugin._ORIGINAL_POOL_ADD_REPOSITORY = None
        datadog_scfw_poetry_plugin._clear_pool_hook()

    def _route_real_command(self, config: Any, pool: Any, token: str = "ddpat_integration") -> _FakeIO:
        from poetry.console.commands.command import Command
        import datadog_scfw_poetry_plugin

        os.environ["SCFW_REGISTRY_TOKEN"] = token

        class _TestCommand(Command):
            name = "scfw-test"

            def __init__(self, poetry_obj: Any) -> None:
                self._test_poetry = poetry_obj

            @property
            def poetry(self) -> Any:
                return self._test_poetry

            def handle(self) -> int:
                return 0

        poetry_obj = types.SimpleNamespace(config=config, pool=pool, file=None)
        io = _FakeIO()
        event = types.SimpleNamespace(command=_TestCommand(poetry_obj), io=io)
        datadog_scfw_poetry_plugin.Plugin()._on_command(event, "console.command", None)
        return io

    def test_version(self) -> None:
        import datadog_scfw_poetry_plugin

        self.assertEqual(datadog_scfw_poetry_plugin.__version__, "0.0.1")

    def test_is_application_plugin(self) -> None:
        from poetry.plugins.application_plugin import ApplicationPlugin
        import datadog_scfw_poetry_plugin

        self.assertTrue(issubclass(datadog_scfw_poetry_plugin.Plugin, ApplicationPlugin))

    def test_loaded_and_activated_by_poetry_plugin_manager(self) -> None:
        from poetry.console.application import Application
        from poetry.plugins.application_plugin import ApplicationPlugin
        from poetry.plugins.plugin_manager import PluginManager
        import datadog_scfw_poetry_plugin

        manager = PluginManager(ApplicationPlugin.group)
        entry_point_names = [ep.name for ep in manager.get_plugin_entry_points()]
        self.assertIn(
            "datadog-scfw",
            entry_point_names,
            "datadog-scfw entry point not found; install the built wheel or package first",
        )

        manager.load_plugins()
        loaded = [p for p in manager._plugins if isinstance(p, datadog_scfw_poetry_plugin.Plugin)]
        self.assertEqual(len(loaded), 1)

        manager.activate(Application())

    def test_evicts_cached_configured_repositories_and_skips_pypi_keyring_lookup(self) -> None:
        from poetry.config.config import Config
        from poetry.repositories.pypi_repository import PyPiRepository
        from poetry.repositories.repository_pool import RepositoryPool

        simple_url = "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/"
        config = Config()
        config.merge({"certificates": {"PyPI": {"cert": "/etc/ssl/custom-ca.pem"}}})
        pool = RepositoryPool(repositories=[PyPiRepository(config=config)], config=config)

        io = self._route_real_command(config, pool, token="ddpat_no_keyring")
        self.assertEqual(io.errors, [])

        replacement = pool.repository("pypi")
        authenticator = replacement._authenticator
        self.assertEqual(replacement.url, simple_url.rstrip("/"))
        self.assertNotIn("PyPI", authenticator.configured_repositories)
        self.assertIn("datadog-scfw-pypi", authenticator.configured_repositories)

        selected = authenticator.get_repository_config_for_url(simple_url)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.name, "datadog-scfw-pypi")

        fake_keyring = mock.Mock()
        fake_keyring.get_password.side_effect = AssertionError("must not query keyring for PyPI")
        fake_keyring.get_credential.side_effect = AssertionError("must not query keyring for PyPI")
        authenticator._password_manager.__dict__["use_keyring"] = True
        authenticator._password_manager.__dict__["keyring"] = fake_keyring

        with mock.patch.object(
            authenticator._password_manager,
            "get_http_auth",
            wraps=authenticator._password_manager.get_http_auth,
        ) as get_http_auth:
            credential = authenticator.get_credentials_for_url(simple_url)

        self.assertEqual(credential.username, "__token__")
        self.assertEqual(credential.password, "ddpat_no_keyring")
        get_http_auth.assert_called_once_with("datadog-scfw-pypi")

        certs = authenticator.get_certs_for_url(simple_url)
        self.assertEqual(str(certs.cert), "/etc/ssl/custom-ca.pem")

    def test_routes_isolated_builder_and_sdist_metadata_pools_through_scfw(self) -> None:
        from build import ProjectBuilder
        from poetry.config.config import Config
        from poetry.console.commands.publish import PublishCommand
        from poetry.factory import Factory
        from poetry.repositories.pypi_repository import PyPiRepository
        from poetry.repositories.repository_pool import RepositoryPool
        from poetry.utils import isolated_build
        import datadog_scfw_poetry_plugin

        simple_url = "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/"
        config = Config()
        config.merge({"certificates": {"PyPI": {"cert": "/etc/ssl/custom-ca.pem"}}})
        pool = RepositoryPool(repositories=[PyPiRepository(config=config)], config=config)

        io = self._route_real_command(config, pool, token="ddpat_isolated")
        self.assertEqual(io.errors, [])

        captured_pools: list[RepositoryPool] = []

        class _FakeIsolatedEnv:
            def __init__(self, env: Any, isolated_pool: RepositoryPool) -> None:
                captured_pools.append(isolated_pool)

            def install(self, requirements: Any, *, constraints: Any = None) -> None:
                pass

        class _FakeBuilder:
            build_system_requires: set[str] = set()

            def get_requires_for_build(self, distribution: str) -> set[str]:
                return set()

        @contextmanager
        def _fake_ephemeral_env(*args: Any, **kwargs: Any) -> Any:
            yield types.SimpleNamespace(python=Path(sys.executable))

        # Path 1: isolated_builder() inside a Poetry project (poetry build / in-project sdist inspection)
        # recreates the project's Poetry instance via Factory().create_poetry().pool -> Factory.create_pool.
        def _fake_create_poetry(self_factory: Any) -> Any:
            return types.SimpleNamespace(pool=Factory.create_pool(Config(), sources=()))

        with (
            mock.patch.object(Factory, "create_poetry", _fake_create_poetry),
            mock.patch.object(isolated_build, "ephemeral_environment", _fake_ephemeral_env),
            mock.patch.object(isolated_build, "IsolatedEnv", _FakeIsolatedEnv),
            mock.patch.object(ProjectBuilder, "from_isolated_env", return_value=_FakeBuilder()),
        ):
            with isolated_build.isolated_builder(Path("."), "wheel"):
                pass

        # Path 2: isolated_builder() fallback when Factory().create_poetry() raises RuntimeError
        # (sdist metadata inspection or -P invoked outside a project cwd).
        with (
            mock.patch.object(Factory, "create_poetry", side_effect=RuntimeError("no project")),
            mock.patch.object(isolated_build, "ephemeral_environment", _fake_ephemeral_env),
            mock.patch.object(isolated_build, "IsolatedEnv", _FakeIsolatedEnv),
            mock.patch.object(ProjectBuilder, "from_isolated_env", return_value=_FakeBuilder()),
        ):
            with isolated_build.isolated_builder(Path("."), "wheel"):
                pass

        self.assertEqual(len(captured_pools), 2)
        for isolated_pool in captured_pools:
            self.assertTrue(isolated_pool.has_repository("pypi"))
            pypi_repo = isolated_pool.repository("pypi")
            self.assertEqual(pypi_repo.url, simple_url.rstrip("/"))
            self.assertTrue(getattr(pypi_repo, "_scfw_firewall_pypi", False))
            self.assertEqual(
                pypi_repo._authenticator.get_repository_config_for_url(simple_url).name,
                "datadog-scfw-pypi",
            )
            fake_keyring = mock.Mock()
            fake_keyring.get_password.side_effect = AssertionError("must not query keyring for PyPI")
            fake_keyring.get_credential.side_effect = AssertionError("must not query keyring for PyPI")
            pypi_repo._authenticator._password_manager.__dict__["use_keyring"] = True
            pypi_repo._authenticator._password_manager.__dict__["keyring"] = fake_keyring
            cred = pypi_repo._authenticator.get_credentials_for_url(simple_url)
            self.assertEqual((cred.username, cred.password), ("__token__", "ddpat_isolated"))
            self.assertEqual(str(pypi_repo._authenticator.get_certs_for_url(simple_url).cert), "/etc/ssl/custom-ca.pem")

        # A project pool that replaced PyPI with its own primary source must remain PyPI-free.
        custom_only_pool = Factory.create_pool(
            Config(),
            sources=[{"name": "corp", "url": "https://corp.example/simple/", "priority": "primary"}],
        )
        self.assertFalse(custom_only_pool.has_repository("pypi"))

        # Skipped commands (e.g. PublishCommand) clear pool routing so subsequent pools stay unrouted.
        publish_event = types.SimpleNamespace(command=PublishCommand(), io=_FakeIO())
        datadog_scfw_poetry_plugin.Plugin()._on_command(publish_event, "console.command", None)
        unrouted_pool = RepositoryPool(repositories=[PyPiRepository()])
        self.assertEqual(unrouted_pool.repository("pypi").url, "https://pypi.org/simple/")
        self.assertFalse(getattr(unrouted_pool.repository("pypi"), "_scfw_firewall_pypi", False))

    def test_preserves_in_memory_pypi_repository_from_packages(self) -> None:
        from poetry.config.config import Config
        from poetry.core.constraints.version import Version
        from poetry.core.packages.package import Package
        from poetry.repositories.pypi_repository import PyPiRepository
        from poetry.repositories.repository import Repository
        from poetry.repositories.repository_pool import RepositoryPool

        config = Config()
        pool = RepositoryPool(repositories=[PyPiRepository(config=config)], config=config)

        io = self._route_real_command(config, pool, token="ddpat_lockfile")
        self.assertEqual(io.errors, [])

        locked_pkg = Package("requests", "2.32.0")
        with mock.patch.object(
            requests.Session,
            "send",
            side_effect=AssertionError("in-memory lockfile pool must not make HTTP requests"),
        ):
            locked_pool = RepositoryPool.from_packages([locked_pkg], config)
            locked_repo = locked_pool.repository("pypi")
            self.assertIs(type(locked_repo), Repository)
            self.assertIsNone(getattr(locked_repo, "url", None))
            self.assertFalse(getattr(locked_repo, "_scfw_firewall_pypi", False))
            self.assertTrue(locked_repo.has_package(locked_pkg))
            resolved = locked_pool.package("requests", Version.parse("2.32.0"))
            self.assertEqual(resolved, locked_pkg)


class PluginBehaviorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_send = requests.Session.send
        self._orig_env = os.environ.copy()
        self._orig_cwd = os.getcwd()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)

        stub_modules: dict[str, types.ModuleType] = {}

        def _reg(name: str, attrs: dict[str, Any] | None = None) -> types.ModuleType:
            mod = types.ModuleType(name)
            for key, value in (attrs or {}).items():
                setattr(mod, key, value)
            stub_modules[name] = mod
            return mod

        _reg("cleo")
        _reg("cleo.events")
        _reg("cleo.events.console_events", {"COMMAND": "console.command"})
        _reg("poetry")
        _reg("poetry.plugins")
        _reg("poetry.plugins.application_plugin", {"ApplicationPlugin": _StubApplicationPlugin})
        _reg("poetry.console")
        _reg("poetry.console.commands")
        _reg("poetry.console.commands.command", {"Command": _StubCommand})
        _reg("poetry.console.commands.publish", {"PublishCommand": _StubPublishCommand})
        _reg("poetry.console.commands.self")
        _reg("poetry.console.commands.self.self_command", {"SelfCommand": _StubSelfCommand})
        _reg("poetry.repositories")
        _reg("poetry.repositories.legacy_repository", {"LegacyRepository": _StubLegacyRepository})

        self._saved_modules: dict[str, Any] = {}
        for mod_name in (*stub_modules.keys(), "datadog_scfw_poetry_plugin"):
            self._saved_modules[mod_name] = sys.modules.get(mod_name, _MISSING)

        for mod_name, mod_obj in stub_modules.items():
            sys.modules[mod_name] = mod_obj

        sys.modules.pop("datadog_scfw_poetry_plugin", None)
        self.plugin_mod: Any = importlib.import_module("datadog_scfw_poetry_plugin")

        for var in (
            "SCFW_REGISTRY_TOKEN",
            "SCFW_REGISTRY_URL",
            "SCFW_PYPI_REGISTRY_URL",
            "SCFW_REGISTRY_HOST",
            "SCFW_CONTEXT",
            "SCFW_CHECK_HOSTNAME",
            "SCFW_TEST_REMOTE",
        ):
            os.environ.pop(var, None)

    def tearDown(self) -> None:
        os.chdir(self._orig_cwd)
        os.environ.clear()
        os.environ.update(self._orig_env)

        requests.Session.send = self._orig_send  # type: ignore[method-assign]
        self.plugin_mod._ORIGINAL_SESSION_SEND = None
        self.plugin_mod._HOOK_STATE["registry"] = None
        self.plugin_mod._HOOK_STATE["header"] = None
        self.plugin_mod._HOOK_STATE["auth"] = None
        self.plugin_mod._ORIGINAL_POOL_ADD_REPOSITORY = None
        self.plugin_mod._clear_pool_hook()

        for mod_name, prev in self._saved_modules.items():
            if prev is _MISSING:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = prev

        self._tmpdir.cleanup()

    def test_activate_registers_command_listener(self) -> None:
        app = types.SimpleNamespace(event_dispatcher=_FakeDispatcher())
        plugin = self.plugin_mod.Plugin()
        plugin.activate(app)
        self.assertEqual(len(app.event_dispatcher.listeners), 1)
        self.assertEqual(app.event_dispatcher.listeners[0][0], "console.command")

    def test_routes_pypi_preserves_priority_and_clears_lockfile_source(self) -> None:
        _write_token(self.tmp_path, "ddpat_secret_value")
        fake_bin = _make_fake_git(self.tmp_path, "git@github.com:DataDog/poetry-demo.git")
        os.environ["HOME"] = str(self.tmp_path)
        os.environ["PATH"] = fake_bin
        os.chdir(self.tmp_path)

        sent_headers: list[tuple[str, dict[str, str]]] = []

        def fake_send(session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> str:
            sent_headers.append((request.url or "", dict(request.headers)))
            return "ok"

        requests.Session.send = fake_send  # type: ignore[method-assign]

        poetry = _FakePoetry(has_pypi=True, priority="supplemental")
        event = types.SimpleNamespace(command=_StubCommand(poetry), io=_FakeIO())
        self.plugin_mod.Plugin()._on_command(event, "console.command", None)

        self.assertEqual(event.io.errors, [])
        self.assertEqual(len(poetry.config.merged), 1)
        merged = poetry.config.merged[0]
        self.assertNotIn("PyPI", merged.get("http-basic", {}), "must never store token under http-basic.PyPI")
        self.assertNotIn("PyPI", merged.get("repositories", {}))
        self.assertEqual(
            merged["repositories"],
            {"datadog-scfw-pypi": {"url": "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/"}},
        )
        self.assertEqual(
            merged["http-basic"],
            {"datadog-scfw-pypi": {"username": "__token__", "password": "ddpat_secret_value"}},
        )

        self.assertEqual(poetry.pool.removed, ["pypi"])
        repo, priority = poetry.pool.repositories["pypi"]
        self.assertEqual(priority, "supplemental")
        self.assertEqual(repo.url, "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/")

        # FirewallPyPI strips source metadata so poetry.lock keeps standard PyPI entries.
        pkg1 = repo.package("requests", "2.32.0")
        self.assertIsNone(pkg1._source_type)
        self.assertIsNone(pkg1._source_url)
        self.assertIsNone(pkg1._source_reference)
        pkg2 = repo._package("requests", "2.32.0")
        self.assertIsNone(pkg2._source_type)
        self.assertIsNone(pkg2._source_url)
        self.assertIsNone(pkg2._source_reference)

        # requests.Session.send attaches Authorization and X-SCFW only to /pypi-proxy/ and strips both off-prefix.
        expected_auth = "Basic " + base64.b64encode(b"__token__:ddpat_secret_value").decode("ascii")
        session = requests.Session()
        proxy_req = requests.Request(
            "GET", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/files/requests/2.32.0/abc/requests.whl"
        ).prepare()
        session.send(proxy_req)

        redirect_req = requests.Request(
            "GET",
            "https://files.pythonhosted.org/packages/requests-2.32.0-py3-none-any.whl",
            headers={"X-SCFW": "should-be-stripped", "Authorization": expected_auth},
        ).prepare()
        session.send(redirect_req)

        pypi_org_req = requests.Request("GET", "https://pypi.org/simple/requests/").prepare()
        session.send(pypi_org_req)

        evil_host_req = requests.Request(
            "GET", "https://api.datadoghq.com.evil.test/api/v2/scfw/registry/pypi-proxy/simple/"
        ).prepare()
        session.send(evil_host_req)

        private_repo_req = requests.Request(
            "GET",
            "https://artifactory.internal.test/simple/pkg/",
            headers={"Authorization": "Basic Y29ycDpwYXNz"},
        ).prepare()
        session.send(private_repo_req)

        self.assertEqual(len(sent_headers), 5)
        proxy_headers = sent_headers[0][1]
        redirect_headers = sent_headers[1][1]
        pypi_org_headers = sent_headers[2][1]
        evil_host_headers = sent_headers[3][1]
        private_repo_headers = sent_headers[4][1]

        self.assertEqual(proxy_headers["Authorization"], expected_auth)
        self.assertIn("X-SCFW", proxy_headers)
        self.assertNotIn("X-SCFW", redirect_headers)
        self.assertNotIn("Authorization", redirect_headers)
        self.assertNotIn("Authorization", pypi_org_headers)
        self.assertNotIn("X-SCFW", pypi_org_headers)
        self.assertNotIn("Authorization", evil_host_headers)
        self.assertNotIn("X-SCFW", evil_host_headers)
        self.assertEqual(private_repo_headers["Authorization"], "Basic Y29ycDpwYXNz")

        payload = _decode_strict_base64_json(proxy_headers["X-SCFW"])
        self.assertTrue(set(payload).issubset(ALLOWED_KEYS))
        self.assertEqual(payload["hostname"], socket.gethostname())
        self.assertEqual(payload["cwd"], os.getcwd())
        self.assertEqual(payload["repository_url"], "ssh://github.com/DataDog/poetry-demo.git")
        self.assertNotIn("command", payload)

    def test_command_filtering_skips_non_project_self_publish_and_missing_pypi(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        _write_token(self.tmp_path)

        plugin = self.plugin_mod.Plugin()
        cases = [
            object(),
            _StubSelfCommand(_FakePoetry()),
            _StubPublishCommand(_FakePoetry()),
            _StubCommand(no_project=True),
            _StubCommand(_FakePoetry(has_pypi=False)),
        ]
        for cmd in cases:
            event = types.SimpleNamespace(command=cmd, io=_FakeIO())
            plugin._on_command(event, "console.command", None)
            self.assertEqual(event.io.errors, [])
            if hasattr(cmd, "_poetry") and cmd._poetry is not None:
                self.assertEqual(cmd._poetry.config.merged, [])

    def test_scfw_context_off_and_check_hostname_precedence(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        _write_token(self.tmp_path)
        os.environ["PATH"] = _make_fake_git(self.tmp_path, "", exit_code=1)

        captured: list[dict[str, str]] = []

        def fake_send(session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> str:
            captured.append(dict(request.headers))
            return "ok"

        requests.Session.send = fake_send  # type: ignore[method-assign]

        # SCFW_CONTEXT=off omits X-SCFW while still attaching Basic auth to SCFW requests.
        os.environ["SCFW_CONTEXT"] = "off"
        plugin = self.plugin_mod.Plugin()
        plugin._on_command(
            types.SimpleNamespace(command=_StubCommand(_FakePoetry()), io=_FakeIO()), "console.command", None
        )

        session = requests.Session()
        req1 = requests.Request("GET", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/").prepare()
        session.send(req1)
        self.assertNotIn("X-SCFW", captured[-1])
        self.assertEqual(
            captured[-1]["Authorization"],
            "Basic " + base64.b64encode(b"__token__:ddpat_token123").decode("ascii"),
        )

        # SCFW_CHECK_HOSTNAME=scfw-check-* takes precedence over SCFW_CONTEXT=off.
        os.environ["SCFW_CHECK_HOSTNAME"] = "scfw-check-poetry-123"
        plugin._on_command(
            types.SimpleNamespace(command=_StubCommand(_FakePoetry()), io=_FakeIO()), "console.command", None
        )

        # Hook installation must be idempotent (only wrapped once).
        req2 = requests.Request("GET", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/").prepare()
        session.send(req2)
        self.assertEqual(_decode_strict_base64_json(captured[-1]["X-SCFW"]), {"hostname": "scfw-check-poetry-123"})

    def test_registry_resolution_precedence(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        self.assertEqual(
            self.plugin_mod._registry_url(),
            "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/",
        )

        cfg_dir = self.tmp_path / ".config" / "datadog-scfw"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "poetry-registry").write_text("api.datadoghq.eu\n", encoding="utf-8")
        self.assertEqual(
            self.plugin_mod._registry_url(),
            "https://api.datadoghq.eu/api/v2/scfw/registry/pypi-proxy/",
        )

        os.environ["SCFW_REGISTRY_HOST"] = "api.us3.datadoghq.com"
        self.assertEqual(
            self.plugin_mod._registry_url(),
            "https://api.us3.datadoghq.com/api/v2/scfw/registry/pypi-proxy/",
        )

        # An npm-shaped SCFW_REGISTRY_URL must not override Poetry's PyPI registry URL.
        os.environ["SCFW_REGISTRY_URL"] = "https://api.datadoghq.com/api/v2/scfw/registry/npm/"
        self.assertEqual(
            self.plugin_mod._registry_url(),
            "https://api.us3.datadoghq.com/api/v2/scfw/registry/pypi-proxy/",
        )

        os.environ["SCFW_PYPI_REGISTRY_URL"] = "https://custom.example.test/pypi-proxy"
        self.assertEqual(self.plugin_mod._registry_url(), "https://custom.example.test/pypi-proxy/")

    def test_token_resolution_precedence_and_fallback(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)

        # SCFW_REGISTRY_TOKEN works without a local token file and trims surrounding whitespace.
        os.environ["SCFW_REGISTRY_TOKEN"] = "  ddpat_ci_token\n"
        poetry_env_only = _FakePoetry()
        io_env_only = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry_env_only), io=io_env_only), "console.command", None
        )
        self.assertEqual(io_env_only.errors, [])
        self.assertEqual(
            poetry_env_only.config.merged[0]["http-basic"],
            {"datadog-scfw-pypi": {"username": "__token__", "password": "ddpat_ci_token"}},
        )

        # SCFW_REGISTRY_TOKEN takes precedence over ~/.config/datadog-scfw/poetry-token.
        _write_token(self.tmp_path, "ddpat_file_token")
        self.assertEqual(self.plugin_mod._token(), "ddpat_ci_token")

        # Empty or whitespace-only SCFW_REGISTRY_TOKEN falls back to the token file.
        for blank in ("", "   \t\n"):
            os.environ["SCFW_REGISTRY_TOKEN"] = blank
            self.assertEqual(self.plugin_mod._token(), "ddpat_file_token")

        os.environ.pop("SCFW_REGISTRY_TOKEN", None)
        self.assertEqual(self.plugin_mod._token(), "ddpat_file_token")

    def test_missing_or_empty_token_reports_warning_without_crashing(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)

        # Missing token file (and unset SCFW_REGISTRY_TOKEN).
        poetry = _FakePoetry()
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )

        self.assertEqual(len(io.errors), 1)
        self.assertIn("Datadog Supply-Chain Firewall isn't used for this command", io.errors[0])
        self.assertEqual(poetry.config.merged, [])
        self.assertEqual(poetry.pool.removed, [])

        # Whitespace-only SCFW_REGISTRY_TOKEN with an empty token file still warns cleanly.
        _write_token(self.tmp_path, "   ")
        os.environ["SCFW_REGISTRY_TOKEN"] = "  \n"
        poetry_empty = _FakePoetry()
        io_empty = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry_empty), io=io_empty), "console.command", None
        )

        self.assertEqual(len(io_empty.errors), 1)
        self.assertIn("empty token file", io_empty.errors[0])
        self.assertEqual(poetry_empty.config.merged, [])
        self.assertEqual(poetry_empty.pool.removed, [])

    def test_sanitizes_repository_url_before_encoding(self) -> None:
        self.assertTrue(_SHARED_SANITIZE_CASES)
        _write_token(self.tmp_path)
        bin_dir = self.tmp_path / "bin"
        bin_dir.mkdir()
        git_script = bin_dir / "git"
        git_script.write_text('#!/bin/sh\nprintf "%s\n" "$SCFW_TEST_REMOTE"\n', encoding="utf-8")
        git_script.chmod(0o755)
        os.environ["HOME"] = str(self.tmp_path)
        os.environ["PATH"] = str(bin_dir)
        os.chdir(self.tmp_path)

        captured: list[dict[str, str]] = []

        def fake_send(session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> str:
            captured.append(dict(request.headers))
            return "ok"

        requests.Session.send = fake_send  # type: ignore[method-assign]

        for case in _SHARED_SANITIZE_CASES:
            with self.subTest(case=case["name"]):
                os.environ["SCFW_TEST_REMOTE"] = case["input"]
                self.plugin_mod.Plugin()._on_command(
                    types.SimpleNamespace(command=_StubCommand(_FakePoetry()), io=_FakeIO()),
                    "console.command",
                    None,
                )
                req = requests.Request("GET", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/").prepare()
                requests.Session().send(req)

                raw_header = captured[-1]["X-SCFW"]
                payload = _decode_strict_base64_json(raw_header)
                expected = case["expected"]
                if not expected:
                    self.assertNotIn("repository_url", payload, case["name"])
                else:
                    self.assertEqual(payload["repository_url"], expected, case["name"])
                secret = case.get("secret")
                if secret:
                    self.assertNotIn(secret, raw_header, case["name"])
                    self.assertNotIn(secret, json.dumps(payload), case["name"])

    def test_preserves_source_order_and_disable_cache(self) -> None:
        _write_token(self.tmp_path)
        os.environ["HOME"] = str(self.tmp_path)

        poetry = _FakePoetry(
            has_pypi=True,
            priority="supplemental",
            disable_cache=True,
            extra_repos=[("mirror", "supplemental"), ("explicit-only", "explicit")],
        )
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )

        self.assertEqual(io.errors, [])
        self.assertEqual(
            [repo.name.lower() for repo in poetry.pool.all_repositories],
            ["pypi", "mirror", "explicit-only"],
        )
        pypi_repo = poetry.pool.repository("pypi")
        self.assertIs(pypi_repo._disable_cache, True)
        self.assertEqual(poetry.pool.get_priority("pypi"), "supplemental")
        self.assertEqual(poetry.pool.get_priority("mirror"), "supplemental")
        self.assertEqual(poetry.pool.get_priority("explicit-only"), "explicit")

    def test_keeps_original_pypi_when_replacement_construction_fails(self) -> None:
        _write_token(self.tmp_path)
        os.environ["HOME"] = str(self.tmp_path)

        class _FailingLegacyRepository:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                raise ValueError("invalid registry url")

        sys.modules["poetry.repositories.legacy_repository"].LegacyRepository = _FailingLegacyRepository  # type: ignore[attr-defined]

        poetry = _FakePoetry(has_pypi=True, priority="primary")
        original_pypi = poetry.pool.repository("pypi")
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )

        self.assertEqual(len(io.errors), 1)
        self.assertIn("invalid registry url", io.errors[0])
        self.assertEqual(poetry.config.merged, [])
        self.assertTrue(poetry.pool.has_repository("pypi"))
        self.assertIs(poetry.pool.repository("pypi"), original_pypi)
        self.assertEqual(poetry.pool.removed, [])
        self.assertIsNone(self.plugin_mod._HOOK_STATE["auth"])

    def test_uppercase_registry_hostname_matches_normalized_requests(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        _write_token(self.tmp_path, "ddpat_upper")
        os.environ["SCFW_PYPI_REGISTRY_URL"] = "https://API.DATADOGHQ.COM/api/v2/scfw/registry/pypi-proxy"

        sent: list[dict[str, str]] = []
        requests.Session.send = lambda self_s, req, **kw: sent.append(dict(req.headers))  # type: ignore[method-assign]

        poetry = _FakePoetry()
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )
        self.assertEqual(io.errors, [])

        # Requests normalizes the hostname to lowercase in PreparedRequest.url.
        req = requests.Request(
            "GET", "https://API.DATADOGHQ.COM/api/v2/scfw/registry/pypi-proxy/simple/requests/"
        ).prepare()
        self.assertIsNotNone(req.url)
        self.assertTrue((req.url or "").startswith("https://api.datadoghq.com/"))
        requests.Session().send(req)

        expected_auth = "Basic " + base64.b64encode(b"__token__:ddpat_upper").decode("ascii")
        self.assertEqual(sent[-1]["Authorization"], expected_auth)
        self.assertIn("X-SCFW", sent[-1])
        self.assertEqual(
            poetry.config.merged[0]["repositories"]["datadog-scfw-pypi"]["url"],
            "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/",
        )

    def test_preserves_pypi_certificates_and_rebinds_replacement_authenticator(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        _write_token(self.tmp_path, "ddpat_tls")
        os.environ.pop("SCFW_PYPI_REGISTRY_URL", None)

        class _FakeAuthenticator:
            def __init__(self) -> None:
                self.configured_repositories: dict[str, str] = {"PyPI": "stale"}
                self._configured_repositories: dict[str, str] | None = {"PyPI": "stale"}
                self.added: list[tuple[str, str]] = []
                self.cleared = False

                def _lookup(url: str) -> str:
                    return url

                _lookup.cache_clear = self._mark_cleared  # type: ignore[attr-defined]
                self.get_repository_config_for_url = _lookup

            def _mark_cleared(self) -> None:
                self.cleared = True

            def add_repository(self, name: str, url: str) -> None:
                assert "configured_repositories" not in self.__dict__, "must evict cached_property before re-registering"
                assert self._configured_repositories is None, "must drop stale PyPI entry before re-registering"
                self.added.append((name, url))

        fake_auth = _FakeAuthenticator()

        class _RepoWithAuth(_StubLegacyRepository):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                self._authenticator = fake_auth

        sys.modules["poetry.repositories.legacy_repository"].LegacyRepository = _RepoWithAuth  # type: ignore[attr-defined]

        poetry = _FakePoetry()
        poetry.config = _FakeConfig(
            {
                "certificates": {
                    "PyPI": {
                        "cert": "/etc/ssl/custom-ca.pem",
                        "client-cert": "/etc/ssl/client.pem",
                    }
                }
            }
        )
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )
        self.assertEqual(io.errors, [])

        merged = poetry.config.merged[0]
        self.assertEqual(
            merged["certificates"],
            {
                "datadog-scfw-pypi": {
                    "cert": "/etc/ssl/custom-ca.pem",
                    "client-cert": "/etc/ssl/client.pem",
                }
            },
        )
        self.assertIsNone(poetry.config.get("http-basic.PyPI.password"))
        self.assertEqual(
            fake_auth.added,
            [("datadog-scfw-pypi", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/")],
        )
        self.assertIs(fake_auth.cleared, True)

    def test_rejects_non_https_registry_override(self) -> None:
        os.environ["HOME"] = str(self.tmp_path)
        _write_token(self.tmp_path, "ddpat_secret")
        os.environ["SCFW_PYPI_REGISTRY_URL"] = "http://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/"

        with self.assertRaisesRegex(ValueError, "HTTPS"):
            self.plugin_mod._registry_url()

        poetry = _FakePoetry()
        original_pypi = poetry.pool.repository("pypi")
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )

        self.assertEqual(len(io.errors), 1)
        self.assertIn("HTTPS", io.errors[0])
        self.assertEqual(poetry.config.merged, [])
        self.assertIs(poetry.pool.repository("pypi"), original_pypi)
        self.assertEqual(poetry.pool.removed, [])
        self.assertIsNone(self.plugin_mod._HOOK_STATE["registry"])
        self.assertIsNone(self.plugin_mod._HOOK_STATE["auth"])

    def test_uses_poetry_project_dir_for_p_flag(self) -> None:
        shell_dir = self.tmp_path / "shell"
        project_dir = self.tmp_path / "other-project"
        shell_dir.mkdir()
        project_dir.mkdir()
        pyproject = project_dir / "pyproject.toml"
        pyproject.write_text("[project]\nname = 'demo'\n", encoding="utf-8")

        _write_token(self.tmp_path, "ddpat_p_flag")
        bin_dir = self.tmp_path / "bin"
        bin_dir.mkdir()
        git_script = bin_dir / "git"
        git_script.write_text(
            f'#!/bin/sh\nif [ "$1" = "-C" ] && [ "$2" = "{project_dir}" ]; then\n'
            '  printf "https://github.com/DataDog/project-p-flag.git\n"\n'
            "  exit 0\nfi\nexit 1\n",
            encoding="utf-8",
        )
        git_script.chmod(0o755)

        os.environ["HOME"] = str(self.tmp_path)
        os.environ["PATH"] = str(bin_dir)
        os.chdir(shell_dir)

        sent: list[dict[str, str]] = []
        requests.Session.send = lambda self_s, req, **kw: sent.append(dict(req.headers))  # type: ignore[method-assign]

        poetry = _FakePoetry()
        poetry.file = types.SimpleNamespace(path=pyproject)  # type: ignore[attr-defined]
        io = _FakeIO()
        self.plugin_mod.Plugin()._on_command(
            types.SimpleNamespace(command=_StubCommand(poetry), io=io), "console.command", None
        )
        self.assertEqual(io.errors, [])

        req = requests.Request("GET", "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/simple/").prepare()
        requests.Session().send(req)
        payload = _decode_strict_base64_json(sent[-1]["X-SCFW"])
        self.assertEqual(payload["cwd"], str(project_dir))
        self.assertEqual(payload["repository_url"], "https://github.com/DataDog/project-p-flag.git")


if __name__ == "__main__":
    unittest.main()
