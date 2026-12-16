# Contributing to Supply Chain Firewall Plugins

## :hammer_and_wrench: Setting up for development

To set up for development and testing, clone the repository, create a Python
virtual environment with `build` and Poetry 2.x installed (requires Python
3.9+ and Node.js 20+), and build the release artifacts:

```bash
git clone https://github.com/DataDog/supply-chain-firewall-plugins.git
cd supply-chain-firewall-plugins
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install build "poetry>=2,<3"
./scripts/package-release.sh
```

## :test_tube: Testing

Install the rebuilt Poetry plugin wheel and execute the test suites for all
three plugins:

```bash
python3 -m pip install --force-reinstall --no-deps dist/datadog_scfw_poetry_plugin-*.whl
python3 -m unittest discover -s plugins/poetry/tests -v
npm --prefix plugins/yarn test
npm --prefix plugins/pnpm test
```

## :bug: Creating issues

Before opening a new issue, first check to see whether the same or a
similar issue already exists. If not, please feel free to open a new
issue while selecting an appropriate label (bug, enhancement, etc.) to
assist with issue prioritization.

## :white_check_mark: Opening pull requests

To work on an issue, create a new branch following the naming scheme
`<GitHub username>/<branch-function>`. When you have finished making
your changes, create a pull request with a succinct description of 1)
the issue your pull request addresses, 2) the changes you have made
and 3) any special information a reviewer should be aware of.
