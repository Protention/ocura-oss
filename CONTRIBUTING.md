# Contributing to Ocura OSS

Thank you for contributing to Ocura OSS. Its scope is narrow, and focused changes support direct review and verification.

## Before you start

- Check the [known issues](docs/known-issues.md) and search the existing issues before opening a new one.
- Open an issue before proposing a new command, record field, or compatibility surface.
- Keep changes within the local `run -> evidence -> branch point -> branch -> rerun -> compare` concept.
- Do not include credentials, private records, generated `.ocura-oss/` state, or sensitive command output.
- Keep detailed planning notes and AI-assisted reviews out of the repository. Add a short summary to [the planning page](docs/planning/README.md) instead.

Bug reports are most useful when they include the operating system, Python version, command used, expected result, and observed result. Remove secrets from commands and logs before sharing them.

## Development setup

Create and activate a virtual environment, then install the package and development tools:

```console
python -m venv .venv
python -m pip install --upgrade pip
python -m pip install -e . build mypy ruff twine
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`. On Linux or macOS, use `source .venv/bin/activate`.

## Checks

Run these checks before opening a pull request:

```console
python -m unittest discover -s tests
python -m unittest discover -s tools/migrations/tests
python -m ruff check src tests tools examples
python -m ruff format --check src tests tools examples
python -m mypy src/ocura_oss
python -m mypy --strict tools/migrations/migrate_0_4.py
python tools/check_release.py
python -m build
python -m twine check dist/*
```

Continuous integration runs the tests on Linux, macOS, and Windows for each supported
Python version. It runs the remaining checks once, and checks types for each of those
systems. It then installs the built wheel and the built source distribution on all three
systems and runs the tests against the installed copy. It also installs the wheel in a
virtual environment, as the README says to, and activates it in bash and in both
PowerShell versions. There it runs the README's commands, using
`.github/scripts/quickstart.sh` and `.github/scripts/quickstart.ps1`, and
`.github/scripts/environment.py` checks that runs start that environment's programs.
When you change a command that the README shows, update the two quickstart scripts to match.

You do not need a Mac to test on one. Every pull request runs the suite on GitHub's macOS
machines, and `gh workflow run ci.yml --ref BRANCH` runs it on a pushed branch without one.
`.github/scripts/macos.py` adds what the suite leaves out there, such as Ctrl+C in a real
terminal and the `PATH` that an app gets.

The test suite uses `unittest`; pytest is not required. Please add or update tests when behavior changes, and update the README and changelog when a public command or record changes.

The primary [history example](examples/history/README.md) is covered by the normal
test suite and the Ruff checks above. Fuller demonstrations and their tests live
on the semi-permanent [`examples/0.11` branch](https://github.com/Protention/ocura-oss/tree/examples/0.11);
make changes to those examples on that branch and follow the selected guide's
checks. The [autoregressive guide](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/autoregressive/README.md)
describes its optional backend checks. The examples branch runs PyTorch and JAX
on Linux in CI; it does not run the Ray check. Core CI requires no training frameworks.

Example tests keep framework imports optional. Example scripts, requirements,
and tests stay outside both package distributions. The core package stays
dependency-free.

## Pull requests

A pull request should explain what changed, why the change belongs in this research package, and how it was verified. Keep unrelated cleanup separate so reviewers can evaluate the behavior directly.

Contributions accepted into this repository are released under the Apache License 2.0. Only submit work you have the right to contribute.

## Releases

The package version is declared once, as `__version__` in `src/ocura_oss/__init__.py`.
The newest `CHANGELOG.md` heading and the `Version X.Y.Z.` line in each reference
document must name the same version; `python tools/check_release.py` reports any
that do not. A changelog entry may be dated `Unreleased` until its release.

To release, a maintainer:

1. Sets the version, the changelog heading and date, and the document version lines,
   updates the [known issues](docs/known-issues.md), then merges that change to `main`.
2. Tags the merged commit `vX.Y.Z` and pushes the tag.

The release workflow then repeats the checks against the tag, builds the wheel and
source distribution, publishes them to PyPI through Trusted Publishing, and creates
the GitHub release from the changelog entry. It also fails if the wheel gains a
runtime dependency, contains files outside the package, or exceeds its size budget.
