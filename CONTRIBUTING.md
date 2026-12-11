# Contributing to Supply Chain Firewall Plugins

## Setting up for development

Clone the repository and ensure you have Python 3.11+ (Python 3.12 in CI; required for repository checks such as `check_licenses.py`, while the Poetry plugin itself supports Python 3.9+) and Node.js 20+ installed:

```bash
git clone https://github.com/DataDog/supply-chain-firewall-plugins.git
cd supply-chain-firewall-plugins
```

Create a virtual environment and install `build` and `poetry` to package and test the Poetry plugin locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install build "poetry>=2,<3"
```

## Testing and packaging

Build all release artifacts, verify `dist/SHA256SUMS`, install the built Poetry plugin wheel, and run unit tests for each plugin:

```bash
./scripts/package-release.sh
python3 -m pip install --force-reinstall --no-deps dist/datadog_scfw_poetry-*.whl
python3 -m unittest discover -s plugins/poetry/tests -v
npm --prefix plugins/yarn test
npm --prefix plugins/pnpm test
```

Run the OSPO and license check before opening a pull request:

```bash
python3 .github/scripts/check_licenses.py
```

## License headers and third-party dependencies

- Every source file (`.py`, `.cjs`, `.js`, `.sh`) must begin with the Datadog Apache-2.0 license header.
- Any third-party runtime dependency added to a plugin must use a permissive license compatible with Apache-2.0 and be recorded in `LICENSE-3rdparty.csv`.

## Creating issues

Before opening a new issue, check whether a similar issue already exists. If not, open an issue using the repository templates and select the relevant plugin.

## Opening pull requests

Create a branch following the naming scheme `<GitHub username>/<branch-function>`. When your changes are ready, open a pull request describing the motivation, summary of changes, testing performed, and recovery guidance.
