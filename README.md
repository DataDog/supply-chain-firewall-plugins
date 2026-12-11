# Datadog Supply Chain Firewall Plugins

Package manager client plugins for [Datadog Supply Chain Firewall (SCFW)](https://github.com/DataDog/supply-chain-firewall) Registry.

## Plugins

| Package Manager | Directory | Release Asset |
| --- | --- | --- |
| Poetry | `plugins/poetry/` | `datadog_scfw_poetry-<version>-py3-none-any.whl` |
| Yarn Berry (2+) | `plugins/yarn/` | `plugin-datadog-scfw.cjs` |
| pnpm | `plugins/pnpm/` | `pnpm-scfw-context.cjs` |

All plugin artifacts are distributed exclusively as versioned assets attached to [GitHub Releases](https://github.com/DataDog/supply-chain-firewall-plugins/releases) along with a `SHA256SUMS` manifest.

## Installing from a pinned release

Download the release asset and `SHA256SUMS` for a pinned version tag (for example, `v0.0.1`), verify the checksum before installing, and wire the plugin into your package manager.

### 1. Download and verify SHA-256 checksums

```bash
TAG="v0.0.1"
VERSION="${TAG#v}"
BASE_URL="https://github.com/DataDog/supply-chain-firewall-plugins/releases/download/${TAG}"

curl -fsSLO "${BASE_URL}/SHA256SUMS"
curl -fsSLO "${BASE_URL}/datadog_scfw_poetry-${VERSION}-py3-none-any.whl"
curl -fsSLO "${BASE_URL}/plugin-datadog-scfw.cjs"
curl -fsSLO "${BASE_URL}/pnpm-scfw-context.cjs"

# Linux (GNU coreutils)
sha256sum -c SHA256SUMS

# macOS
shasum -a 256 -c SHA256SUMS
```

To verify a single downloaded asset instead of all three, filter `SHA256SUMS` before checking:

```bash
grep "pnpm-scfw-context.cjs" SHA256SUMS | sha256sum -c -
```

### 2. Enable the plugin

- **Poetry**: install the verified wheel directly into Poetry's plugin environment:
  ```bash
  poetry self add "./datadog_scfw_poetry-${VERSION}-py3-none-any.whl"
  ```
- **Yarn Berry (2+)**: place `plugin-datadog-scfw.cjs` in your project or shared plugin directory and register it in `.yarnrc.yml`:
  ```yaml
  plugins:
    - path: ./.yarn/plugins/plugin-datadog-scfw.cjs
      spec: "./.yarn/plugins/plugin-datadog-scfw.cjs"
  ```
- **pnpm**: point pnpm's global or project hook configuration at the verified `pnpm-scfw-context.cjs` file via `pnpmfile` / global pnpmfile configuration.

## Local development and packaging

Run unit tests for all plugins:

```bash
python3 -m unittest discover -s plugins/poetry/tests -v
npm --prefix plugins/yarn test
npm --prefix plugins/pnpm test
```

Build all release artifacts and generate/verify `dist/SHA256SUMS` (requires Python `build`, e.g. `python3 -m pip install build`):

```bash
./scripts/package-release.sh
```

Run the repository license and OSPO compliance checks (requires Python 3.11+; CI runs Python 3.12, while the Poetry plugin itself supports Python 3.9+):

```bash
python3 .github/scripts/check_licenses.py
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development, testing, and pull request guidelines.

## Security

See [SECURITY.md](SECURITY.md) for supported versions and vulnerability reporting instructions.

## License

This repository is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) and [LICENSE-3rdparty.csv](LICENSE-3rdparty.csv) for attribution details.
