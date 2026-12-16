# Datadog Supply Chain Firewall Plugins

Package manager client plugins for [Datadog Supply Chain Firewall (SCFW)](https://github.com/DataDog/supply-chain-firewall) Registry.

## Plugins

| Package Manager | Directory | Release Asset |
| --- | --- | --- |
| Poetry (1.8+) | `plugins/poetry/` | `datadog_scfw_poetry_plugin-<version>-py3-none-any.whl` |
| Yarn Berry (3.2+) | `plugins/yarn/` | `datadog_scfw_yarn_plugin.cjs` |
| pnpm (11+) | `plugins/pnpm/` | `datadog_scfw_pnpm_plugin.cjs` |

All plugin artifacts are distributed exclusively as versioned assets attached to [GitHub Releases](https://github.com/DataDog/supply-chain-firewall-plugins/releases) along with `LICENSE`, `NOTICE`, and a `SHA256SUMS` manifest.

## Installing from a pinned release

Create and switch into a clean, empty directory outside your project before downloading release assets so existing `LICENSE` or `NOTICE` files in your project are not overwritten. Then download the release assets and `SHA256SUMS` for a pinned version tag (for example, `v0.0.1`), verify the checksums before installing, and wire the plugin into your package manager.

### 1. Download and verify SHA-256 checksums

```bash
TAG="v0.0.1"
DOWNLOAD_DIR="${HOME}/.local/share/datadog-scfw-plugins/${TAG}"
mkdir -p "${DOWNLOAD_DIR}"
cd "${DOWNLOAD_DIR}"

BASE_URL="https://github.com/DataDog/supply-chain-firewall-plugins/releases/download/${TAG}"

curl -fsSLO "${BASE_URL}/SHA256SUMS"
WHEEL="$(awk '$2 ~ /^datadog_scfw_poetry_plugin-.*-py3-none-any[.]whl$/ { print $2 }' SHA256SUMS)"

curl -fsSLO "${BASE_URL}/LICENSE"
curl -fsSLO "${BASE_URL}/NOTICE"
curl -fsSLO "${BASE_URL}/${WHEEL}"
curl -fsSLO "${BASE_URL}/datadog_scfw_yarn_plugin.cjs"
curl -fsSLO "${BASE_URL}/datadog_scfw_pnpm_plugin.cjs"

# Linux (GNU coreutils)
sha256sum -c SHA256SUMS

# macOS
shasum -a 256 -c SHA256SUMS
```

To verify a single downloaded asset instead of the full release set, filter `SHA256SUMS` before checking:

```bash
grep "datadog_scfw_pnpm_plugin.cjs" SHA256SUMS | sha256sum -c -
```

### 2. Enable the plugin

- **Poetry**: install the verified local wheel directly into Poetry's environment (see [Poetry's plugin documentation](https://python-poetry.org/docs/plugins/#using-plugins)):
  - If Poetry was installed with `pipx`:
    ```bash
    pipx inject --force --pip-args="--force-reinstall --no-deps" poetry "./${WHEEL}"
    ```
  - If Poetry was installed with `pip` or inside a virtual environment (using Poetry's Python interpreter):
    ```bash
    python3 -m pip install --force-reinstall --no-deps "./${WHEEL}"
    ```
  Installing the verified local wheel directly avoids re-fetching from the network after checksum verification and avoids Poetry 2.x `poetry self add` issues with local `.whl` paths.
- **Yarn Berry (3.2+)**: place `datadog_scfw_yarn_plugin.cjs` in your project or shared plugin directory and register it in `.yarnrc.yml`:
  ```yaml
  plugins:
    - path: ./.yarn/plugins/datadog_scfw_yarn_plugin.cjs
      spec: "./.yarn/plugins/datadog_scfw_yarn_plugin.cjs"
  ```
- **pnpm (11+)**: point pnpm's global hook configuration at the verified `datadog_scfw_pnpm_plugin.cjs` file in `pnpm-workspace.yaml`:
  ```yaml
  globalPnpmfile: /path/to/datadog_scfw_pnpm_plugin.cjs
  ```

## Metadata contract and plugin behavior

All three plugins emit client context for the SCFW Registry gateway:

- UTF-8 JSON object containing only non-empty fields from: `hostname`, `cwd`, `executable`, `repository_url`
- Encoded as standard Base64 with `=` padding and no line breaks
- Setting `SCFW_CONTEXT=off` disables client context emission

> **Metadata visibility:** Because Yarn Berry and pnpm send plain (unsealed) Base64 metadata, `hostname`, `cwd`, `executable`, and `repository_url` are not confidential and may reach non-Datadog hosts (for example, Yarn cross-origin redirects to `registry.npmjs.org` and pnpm's `User-Agent` sent across configured registries). Set `SCFW_CONTEXT=off` if you do not want this context attached.

### Poetry (1.8+) — `datadog_scfw_poetry_plugin`

Python Poetry application plugin (`poetry.application.plugin` entry point `datadog-scfw = datadog_scfw_poetry_plugin:Plugin`):

- Swaps the project's `pypi` repository for `<registry>simple/` at the same priority while clearing package source attributes so `poetry.lock` preserves standard PyPI entries.
- Authenticates with HTTP Basic (`username = "__token__"`, `password` read from `SCFW_REGISTRY_TOKEN` or `~/.config/datadog-scfw/poetry-token`) against `/api/v2/scfw/registry/pypi-proxy/`.
- Attaches `X-SCFW` via `requests.Session.send` only on requests targeting the configured SCFW registry URL and strips `X-SCFW` on non-matching URLs (such as 307 redirects to `files.pythonhosted.org`).
- Reports the Poetry project directory (`poetry.file.path.parent`) as `cwd` and resolves `repository_url` from it (including when invoked from another directory with `-P`).

Configuration environment variables / files (in precedence order):

- Registry URL: `SCFW_PYPI_REGISTRY_URL`, `SCFW_REGISTRY_HOST`, `~/.config/datadog-scfw/poetry-registry`, or default `https://api.datadoghq.com/api/v2/scfw/registry/pypi-proxy/`
- Token: `SCFW_REGISTRY_TOKEN`, or `~/.config/datadog-scfw/poetry-token`
- Onboarding check override: `SCFW_CHECK_HOSTNAME=scfw-check-*` (emits `{"hostname": "<value>"}`, taking precedence over `SCFW_CONTEXT=off`)

### Yarn 3.2+ (Berry) — `datadog_scfw_yarn_plugin.cjs`

Zero-dependency CommonJS Yarn Berry plugin (`wrapNetworkRequest` hook):

- Matches HTTPS requests to `/api/v2/scfw/registry/npm/` (or `SCFW_REGISTRY_URL` when set) that carry a `Bearer` `Authorization` header.
- Attaches the plain standard Base64 UTF-8 JSON metadata in the `X-SCFW` request header.
- Caches per-`cwd` metadata across requests within a Yarn run.

### pnpm (11+) — `datadog_scfw_pnpm_plugin.cjs`

Zero-dependency CommonJS global pnpmfile (`hooks.updateConfig`):

- Activates when pnpm is configured with an SCFW Bearer `_authToken` (in `authConfig` or `rawConfig`) or an SCFW npm registry URL (in `registry`, `registries`, or `registriesByScope`, or matching `SCFW_REGISTRY_URL`).
- Replaces any existing `scfw/<token>` segment in `config.userAgent` and appends `scfw/<base64>`.

## CI setup

Provide a Datadog PAT or SAT via the `SCFW_REGISTRY_TOKEN` secret environment variable so ephemeral CI runners do not need local token files.

### Poetry

Install the verified `datadog_scfw_poetry_plugin` wheel into Poetry's environment (see [Enable the plugin](#2-enable-the-plugin)) and export:

```bash
export SCFW_REGISTRY_TOKEN="<datadog-token>"
# Optional: override the Datadog site or full PyPI proxy URL
export SCFW_REGISTRY_HOST="api.datadoghq.eu" # or SCFW_PYPI_REGISTRY_URL="https://.../pypi-proxy/"
```

No `~/.config/datadog-scfw/poetry-token` or `poetry-registry` file is required when these variables are set.

### Yarn 3.2+ (Berry)

Yarn sends `npmAuthToken` to whatever host package metadata names for an archive, so keep the SCFW origin as that host — the gateway rewrites archive URLs to itself and redirects to the public registry, and Yarn drops the token on that cross-origin redirect. Register `datadog_scfw_yarn_plugin.cjs` in `.yarnrc.yml` under `plugins:`, configure the SCFW registry credentials under `npmRegistries`, and export `SCFW_REGISTRY_TOKEN`:

```yaml
# .yarnrc.yml
npmRegistryServer: "https://api.datadoghq.com/api/v2/scfw/registry/npm"
npmRegistries:
  "https://api.datadoghq.com/api/v2/scfw/registry/npm":
    npmAlwaysAuth: true
    npmAuthToken: "${SCFW_REGISTRY_TOKEN-}"
```

```bash
export SCFW_REGISTRY_TOKEN="<datadog-token>"
yarn install
```

For a custom registry URL, update both `npmRegistryServer` and the `npmRegistries` key, and set `SCFW_REGISTRY_URL` if targeting a custom non-standard path.

### pnpm (11+)

On pnpm 12, version 12.4.1 or later is required so the hook receives registry settings from the CI recipes below. Register `datadog_scfw_pnpm_plugin.cjs` in `pnpm-workspace.yaml`:

```yaml
# pnpm-workspace.yaml
globalPnpmfile: /path/to/datadog_scfw_pnpm_plugin.cjs
```

Supply credentials via user-level `~/.npmrc` with `${SCFW_REGISTRY_TOKEN}` interpolation (no secret stored on disk; pnpm 11/12 only allows env-var interpolation in user-level `~/.npmrc`, not project-level `.npmrc`), or file-free via `pnpm_config__auth` below (`${SCFW_REGISTRY_TOKEN}` interpolation requires pnpm 11.28.0+ on pnpm 11 or pnpm 12.7.0+ on pnpm 12; earlier versions should use user-level `~/.npmrc` instead):

```ini
# ~/.npmrc
registry=https://api.datadoghq.com/api/v2/scfw/registry/npm/
//api.datadoghq.com/api/v2/scfw/registry/npm/:_authToken=${SCFW_REGISTRY_TOKEN}
```

```bash
export SCFW_REGISTRY_TOKEN="<datadog-token>"
pnpm install
```

Or without any `~/.npmrc` file (keeping the token out of process arguments and disk):

```bash
export SCFW_REGISTRY_TOKEN="<datadog-token>"
export pnpm_config__auth='{"https://api.datadoghq.com/api/v2/scfw/registry/npm/":{"@":{"authToken":"${SCFW_REGISTRY_TOKEN}"}}}'
pnpm install --config.registry="https://api.datadoghq.com/api/v2/scfw/registry/npm/"
# Optional: only needed when targeting a custom non-standard path
# SCFW_REGISTRY_URL="https://custom.example.com/npm/"
```

Registry overrides also use user-level `~/.npmrc` or `--config.registry=` (`npm_config_registry` is ignored by pnpm 11/12).

## Local development and packaging

Build all release artifacts and generate/verify `dist/SHA256SUMS` (requires Python `build`, e.g. `python3 -m pip install build`):

```bash
./scripts/package-release.sh
```

Install Poetry 2.x and the rebuilt wheel, then run unit tests for all plugins:

```bash
python3 -m pip install "poetry>=2,<3"
python3 -m pip install --force-reinstall --no-deps dist/datadog_scfw_poetry_plugin-*.whl
python3 -m unittest discover -s plugins/poetry/tests -v
npm --prefix plugins/yarn test
npm --prefix plugins/pnpm test
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development, testing, and pull request guidelines.

## Security

See [SECURITY.md](SECURITY.md) for supported versions and vulnerability reporting instructions.

## License

This repository is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) and [LICENSE-3rdparty.csv](LICENSE-3rdparty.csv) for attribution details.
