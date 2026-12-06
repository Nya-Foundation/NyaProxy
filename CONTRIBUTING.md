# Contributing

## Scope

NyaProxy is feature-complete and in maintenance mode. Bug fixes, security
fixes, dependency updates, and documentation improvements are welcome. Please
open an issue before starting on a new feature: it will usually be declined,
so that the project stays small enough to keep maintained. LLM-gateway
features such as token accounting, model routing, and format translation are
out of scope.

## Setup

```bash
git clone https://github.com/Nya-Foundation/NyaProxy.git
cd NyaProxy
uv sync --all-extras
```

[uv](https://docs.astral.sh/uv/) creates the virtual environment and installs
the locked dependencies and development tools. Run project commands through
it, for example `uv run nyaproxy --help`.

## Checks

Run these before opening a pull request. CI runs the same ones.

```bash
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest
```

## Tests

| Command | Runs |
|---|---|
| `uv run pytest` | Everything, with a coverage report |
| `uv run pytest tests/unit` | Unit tests, in a few seconds |
| `uv run pytest tests/e2e --no-cov` | End-to-end tests, in about two minutes |

The end-to-end tests start a real NyaProxy process and mock upstreams on
local ports. `tests/e2e/test_providers.py` covers the main real-world uses:
it runs the example files in `configs/` against mocks shaped like an
OpenAI-compatible API and the NovelAI image API. A change to an example or to
core proxy behavior should keep those passing.

A bug fix should come with a test that fails without it. Test what a client
or an operator can observe, and wait on a condition rather than sleeping for
a fixed time.

## Configuration schema

The settings models in `nya/config/settings.py` are the single source of
defaults and validation. `nya/schema.json` is generated from them, and a test
fails when the two drift apart. After changing a model, regenerate it:

```bash
uv run python -c "import json; from nya.config.settings import json_schema; print(json.dumps(json_schema(), indent=2))" > nya/schema.json
```

## Pull requests

1. Branch from `main`, the only long-lived branch.
2. Keep the pull request to one change, and say what changed and why.
3. Open it against `main`. It needs passing CI and one maintainer approval.

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/),
because they decide the next version number:

| Prefix | Release |
|---|---|
| `fix:` | Patch |
| `feat:` | Minor |
| A `BREAKING CHANGE:` footer | Major |
| `docs:`, `refactor:`, `test:`, `chore:` | None |

## Releases

Merging to `main` releases automatically. The pipeline runs the checks, builds
and scans the container image, computes the version from the commit messages,
publishes to PyPI, creates a GitHub release with a changelog, and pushes the
images to Docker Hub and GHCR.

## Reporting bugs

Open an [issue](https://github.com/Nya-Foundation/NyaProxy/issues) with the
steps to reproduce, what you expected, what happened, and your environment:
operating system, Python version, and how NyaProxy is installed.
