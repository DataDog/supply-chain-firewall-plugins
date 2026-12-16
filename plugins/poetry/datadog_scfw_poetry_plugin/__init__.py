# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

"""Datadog Supply-Chain Firewall: routes Poetry's PyPI source through the Supply-Chain Firewall registry.

Poetry has no setting for its PyPI URL, so this plugin replaces the "pypi" source of each project command with
the registry's simple index. Packages keep PyPI's poetry.lock entries. Any error leaves Poetry unchanged.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit

from poetry.plugins.application_plugin import ApplicationPlugin
import requests

__version__ = "0.0.1"

DEFAULT_REGISTRY = "https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/"
SOURCE_NAME = "PyPI"
_AUTH_NAME = "datadog-scfw-pypi"
_CONFIG_DIR = (".config", "datadog-scfw")
_REGISTRY_CONFIG_FILE = "poetry-registry"
_TOKEN_CONFIG_FILE = "poetry-token"

_ALLOWED_REPO_SCHEMES = frozenset({"http", "https", "ssh", "git"})
_SCHEME_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_SCP_REMOTE_RE = re.compile(r"^([^/?#@]+@)?(\[[0-9a-fA-F:]+\]|[^/:?#@]+):(.+)$")

_ORIGINAL_SESSION_SEND: Any = None
_HOOK_STATE: dict[str, str | None] = {"registry": None, "header": None, "auth": None}
_ORIGINAL_POOL_ADD_REPOSITORY: Any = None
_POOL_HOOK_STATE: dict[str, Any] = {"simple_url": None, "token": None, "certs": None}


def _normalize_registry(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.lower().startswith("https://"):
        return value.rstrip("/") + "/"
    if _SCHEME_PREFIX_RE.match(value):
        raise ValueError("SCFW PyPI registry must use HTTPS")
    return f"https://{value.rstrip('/')}/api/v2/scfw/registry/pypi-proxy/"


def _registry_url() -> str:
    env_url = os.environ.get("SCFW_PYPI_REGISTRY_URL", "").strip()
    if env_url:
        return _normalize_registry(env_url)
    env_host = os.environ.get("SCFW_REGISTRY_HOST", "").strip()
    if env_host:
        return _normalize_registry(env_host)
    config_path = os.path.join(os.path.expanduser("~"), *_CONFIG_DIR, _REGISTRY_CONFIG_FILE)
    try:
        with open(config_path, encoding="utf-8") as handle:
            configured = handle.read().strip()
        if configured:
            return _normalize_registry(configured)
    except OSError:
        return DEFAULT_REGISTRY
    return DEFAULT_REGISTRY


def _token_file() -> str:
    return os.path.join(os.path.expanduser("~"), *_CONFIG_DIR, _TOKEN_CONFIG_FILE)


def _token() -> str:
    env_token = os.environ.get("SCFW_REGISTRY_TOKEN", "").strip()
    if env_token:
        return env_token
    token_path = _token_file()
    with open(token_path, encoding="utf-8") as handle:
        token = handle.read().strip()
    if not token:
        raise ValueError(f"empty token file: {token_path}")
    return token


def _sanitize_repository_url(raw_url: str) -> str:
    raw = raw_url.strip()
    if not raw:
        return ""
    if _SCHEME_PREFIX_RE.match(raw):
        try:
            parsed = urlsplit(raw)
            port = parsed.port
        except ValueError:
            return ""
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_REPO_SCHEMES or not parsed.hostname:
            return ""
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        if port is not None:
            host = f"{host}:{port}"
        return f"{scheme}://{host}{parsed.path}"
    without_query = re.split(r"[?#]", raw, maxsplit=1)[0]
    match = _SCP_REMOTE_RE.match(without_query)
    if not match or (not match.group(1) and "." not in match.group(2) and ":" not in match.group(2)):
        return ""
    repo_path = match.group(3).lstrip("/")
    if not repo_path:
        return ""
    return f"ssh://{match.group(2)}/{repo_path}"


def _repository(cwd: str) -> str:
    try:
        return _sanitize_repository_url(
            subprocess.run(
                ["git", "-C", cwd, "config", "--get", "remote.origin.url"],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            ).stdout
        )
    except Exception:
        return ""


def _encode_metadata(context: dict[str, str]) -> str | None:
    payload = {key: value for key, value in context.items() if value}
    if not payload:
        return None
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _context_header(cwd: str | None = None) -> str | None:
    check_hostname = os.environ.get("SCFW_CHECK_HOSTNAME", "").strip()
    if check_hostname.startswith("scfw-check-"):
        return _encode_metadata({"hostname": check_hostname})
    if os.environ.get("SCFW_CONTEXT") == "off":
        return None
    resolved_cwd = cwd or os.getcwd()
    return _encode_metadata(
        {
            "hostname": socket.gethostname(),
            "cwd": resolved_cwd,
            "executable": sys.argv[0] if sys.argv else "",
            "repository_url": _repository(resolved_cwd),
        }
    )


def _basic_auth(token: str) -> str:
    encoded = base64.b64encode(f"__token__:{token}".encode()).decode("ascii")
    return f"Basic {encoded}"


def _canonicalize_url(url: str) -> str:
    prepared = requests.PreparedRequest()
    prepared.prepare_url(url, None)
    return prepared.url or url


def _pypi_certificates(config: Any) -> dict[str, Any]:
    if not hasattr(config, "get"):
        return {}
    certs: dict[str, Any] = {}
    for key in ("verify", "cert", "client-cert"):
        # Dotted string key works across Poetry 1.8–2.3 (which only accepts str) and 2.4+.
        value = config.get(f"certificates.{SOURCE_NAME}.{key}")
        if value is not None:
            certs[key] = value
    return certs


def _send_with_scfw_context(self: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> Any:
    registry = _HOOK_STATE["registry"]
    header = _HOOK_STATE["header"]
    auth = _HOOK_STATE["auth"]
    url = request.url or ""
    if registry and url.startswith(registry):
        if auth:
            request.headers["Authorization"] = auth
        if header:
            request.headers["X-SCFW"] = header
        else:
            request.headers.pop("X-SCFW", None)
    else:
        request.headers.pop("X-SCFW", None)
        if auth and request.headers.get("Authorization") == auth:
            request.headers.pop("Authorization", None)
    return _ORIGINAL_SESSION_SEND(self, request, **kwargs)


def _install_context_hook(registry: str, header: str | None, auth: str) -> None:
    global _ORIGINAL_SESSION_SEND
    _HOOK_STATE["registry"] = _canonicalize_url(registry)
    _HOOK_STATE["header"] = header
    _HOOK_STATE["auth"] = auth
    if _ORIGINAL_SESSION_SEND is None:
        _ORIGINAL_SESSION_SEND = requests.Session.send
        requests.Session.send = _send_with_scfw_context  # type: ignore[method-assign]


def _as_pypi(package: Any) -> Any:
    package._source_type = package._source_url = package._source_reference = None
    return package


def _firewall_pypi(config: Any, simple_url: str, *, disable_cache: bool = False) -> Any:
    from poetry.repositories.legacy_repository import LegacyRepository

    class FirewallPyPI(LegacyRepository):
        _scfw_firewall_pypi = True

        # Without source details, packages are locked like PyPI's and installed from the "pypi" source.
        def package(self, *args: Any, **kwargs: Any) -> Any:
            return _as_pypi(super().package(*args, **kwargs))

        def _package(self, *args: Any, **kwargs: Any) -> Any:
            return _as_pypi(super()._package(*args, **kwargs))

    return FirewallPyPI(SOURCE_NAME, simple_url, config=config, disable_cache=disable_cache)


def _build_replacement(
    config: Any,
    simple_url: str,
    token: str,
    *,
    disable_cache: bool = False,
    fallback_certs: dict[str, Any] | None = None,
) -> Any:
    replacement = _firewall_pypi(config, simple_url, disable_cache=disable_cache)
    # Register under a plugin-private config name (never http-basic.PyPI) so secondary PyPiRepository
    # instances cannot leak the token to pypi.org, while Poetry's installer still resolves TLS settings
    # and neither authenticator falls back to the keyring for "PyPI".
    merge_data: dict[str, Any] = {
        "repositories": {_AUTH_NAME: {"url": simple_url}},
        "http-basic": {_AUTH_NAME: {"username": "__token__", "password": token}},
    }
    certs = _pypi_certificates(config) or (dict(fallback_certs) if fallback_certs else {})
    if certs:
        merge_data["certificates"] = {_AUTH_NAME: certs}
    if hasattr(config, "merge"):
        config.merge(merge_data)
    authenticator = getattr(replacement, "_authenticator", None)
    if authenticator is not None:
        # Poetry 2.x caches configured_repositories via @atomic_cached_property in __dict__;
        # Poetry 1.x used _configured_repositories. Evict both so the stale "PyPI" entry is dropped.
        authenticator.__dict__.pop("configured_repositories", None)
        authenticator._configured_repositories = None
        if hasattr(authenticator, "add_repository"):
            authenticator.add_repository(_AUTH_NAME, simple_url)
        if hasattr(authenticator, "reset_credentials_cache"):
            authenticator.reset_credentials_cache()
        elif hasattr(authenticator, "get_repository_config_for_url") and hasattr(
            authenticator.get_repository_config_for_url, "cache_clear"
        ):
            authenticator.get_repository_config_for_url.cache_clear()
    return replacement


def _clear_pool_hook() -> None:
    _POOL_HOOK_STATE["simple_url"] = None
    _POOL_HOOK_STATE["token"] = None
    _POOL_HOOK_STATE["certs"] = None


def _add_repository_with_scfw(self: Any, repository: Any, *args: Any, **kwargs: Any) -> Any:
    simple_url = _POOL_HOOK_STATE["simple_url"]
    token = _POOL_HOOK_STATE["token"]
    if (
        simple_url
        and token
        and getattr(repository, "name", "").lower() == "pypi"
        and getattr(repository, "url", None)
        and not getattr(repository, "_scfw_firewall_pypi", False)
    ):
        repo_auth = getattr(repository, "_authenticator", None)
        config = getattr(repository, "_config", None) or getattr(repo_auth, "_config", None)
        if config is None:
            from poetry.config.config import Config

            config = Config.create()
        disable_cache = bool(getattr(repository, "_disable_cache", False))
        repository = _build_replacement(
            config,
            simple_url,
            token,
            disable_cache=disable_cache,
            fallback_certs=_POOL_HOOK_STATE["certs"],
        )
    return _ORIGINAL_POOL_ADD_REPOSITORY(self, repository, *args, **kwargs)


def _install_pool_hook(simple_url: str, token: str, certs: dict[str, Any]) -> None:
    global _ORIGINAL_POOL_ADD_REPOSITORY
    _POOL_HOOK_STATE["simple_url"] = simple_url
    _POOL_HOOK_STATE["token"] = token
    _POOL_HOOK_STATE["certs"] = dict(certs)
    if _ORIGINAL_POOL_ADD_REPOSITORY is None:
        try:
            from poetry.repositories.repository_pool import RepositoryPool
        except ImportError:
            return
        _ORIGINAL_POOL_ADD_REPOSITORY = RepositoryPool.add_repository
        RepositoryPool.add_repository = _add_repository_with_scfw  # type: ignore[method-assign]


def _replace_pypi(pool: Any, replacement: Any) -> None:
    ordered = [(repo, pool.get_priority(repo.name)) for repo in pool.all_repositories]
    for repo, _ in ordered:
        pool.remove_repository(repo.name)
    for repo, priority in ordered:
        pool.add_repository(replacement if repo.name.lower() == "pypi" else repo, priority=priority)


class Plugin(ApplicationPlugin):
    def activate(self, application: Any) -> None:
        try:
            from cleo.events.console_events import COMMAND

            application.event_dispatcher.add_listener(COMMAND, self._on_command)
        except Exception as error:
            sys.stderr.write(f"Datadog Supply-Chain Firewall: plugin not loaded ({error})\n")

    def _on_command(self, event: Any, event_name: str, dispatcher: Any) -> None:
        try:
            self._route(event.command)
        except Exception as error:
            event.io.write_error_line(
                f"<warning>Datadog Supply-Chain Firewall isn't used for this command: {error}</warning>"
            )

    def _route(self, command: Any) -> None:
        from poetry.console.commands.command import Command
        from poetry.console.commands.publish import PublishCommand
        from poetry.console.commands.self.self_command import SelfCommand

        _clear_pool_hook()
        # Managing Poetry itself never depends on the registry, and publishing never gets the registry's token.
        if not isinstance(command, Command) or isinstance(command, (SelfCommand, PublishCommand)):
            return
        try:
            poetry = command.poetry
        except Exception:
            return  # Not in a project.
        pool = poetry.pool
        if not pool.has_repository("pypi"):
            return  # The project replaced PyPI with its own primary source.
        token = _token()
        registry = _canonicalize_url(_registry_url())
        simple_url = registry + "simple/"
        disable_cache = bool(getattr(pool.repository("pypi"), "_disable_cache", False))
        certs = _pypi_certificates(poetry.config)
        replacement = _build_replacement(poetry.config, simple_url, token, disable_cache=disable_cache)
        project_file = getattr(poetry, "file", None)
        project_path = getattr(project_file, "path", None)
        project_dir = str(project_path.parent) if project_path is not None else None
        _install_context_hook(registry, _context_header(project_dir), _basic_auth(token))
        _install_pool_hook(simple_url, token, certs)
        _replace_pypi(pool, replacement)
