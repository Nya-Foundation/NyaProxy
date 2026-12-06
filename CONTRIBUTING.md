# Contributing to NyaProxy

Thank you for your interest in contributing to NyaProxy! This document outlines the process for contributing to the project and helps ensure a smooth collaboration experience.

## Table of Contents
- [Code of Conduct](#code-of-conduct)
- [Scope](#scope)
- [Development Workflow](#development-workflow)
- [Branch Strategy](#branch-strategy)
- [Setting Up Development Environment](#setting-up-development-environment)
- [Code Style and Standards](#code-style-and-standards)
- [Pull Request Process](#pull-request-process)
- [Testing](#testing)
- [Reporting Bugs](#reporting-bugs)
- [Requesting Features](#requesting-features)
- [Release Process](#release-process)

## Code of Conduct

We expect all contributors to treat each other with respect and maintain a positive, constructive environment. Please be considerate of differing viewpoints and experiences, and focus on what is best for the community and the project.

## Scope

NyaProxy is a transparent, protocol-agnostic key-pool proxy, and it is being
kept small. Bug fixes, security fixes, and documentation are welcome. Open an
issue before starting on a new feature: LLM-gateway features such as token
accounting, model routing, and format translation are out of scope.

## Development Workflow

`main` is the only long-lived branch. Branch from it, open a pull request
against it, and a merge to `main` is a release.

## Branch Strategy

- Use a descriptive branch name:
  - `feature/short-description` for new features
  - `fix/issue-description` for bug fixes
  - `docs/update-description` for documentation changes
  - `refactor/component-name` for code refactoring
- Keep a branch to a single feature or fix

## Setting Up Development Environment

1. Fork the repository
2. Clone your fork:
```bash
git clone https://github.com/your-username/nyaproxy.git
cd nyaproxy
```
3. Add the upstream repository as a remote:
```bash
git remote add upstream https://github.com/Nya-Foundation/nyaproxy.git
```
4. Create a virtual environment:
```bash
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

## Code Style and Standards

NyaProxy uses automated tools to maintain consistent code style and type safety:

- **Ruff**: Python linting, import sorting, and code formatting
- **mypy**: Static type checking of the whole `nya` package

### Configuration settings

Settings are defined once, as pydantic models in `nya/config/settings.py`.
To add one, add the field (with its default and description) to the model,
then run `make schema` to regenerate `nya/schema.json`. Read it in code as
`request.settings.<field>`; there is nothing else to register.

## Pull Request Process

1. Create a branch from `main` for your changes
2. Make your changes following our code style guidelines
3. Add tests for new features or bug fixes
4. Ensure all tests pass locally
5. Push your branch to your fork
6. Open a pull request to the `main` branch of the main repository
7. Ensure the PR description clearly describes the changes and their purpose
8. Ensure the PR passes all CI checks
9. Address any feedback from reviewers

All pull requests require at least one approval from a maintainer before merging.

## Testing

All new code should include tests at the right level:

- Unit tests for isolated functions, classes, and edge cases
- End-to-end tests for proxy behavior that depends on real HTTP routing, config loading, queueing, retries, or upstream responses

The test suite is organized as:

```text
tests/
  unit/   # focused tests for internal logic
  e2e/    # true local proxy + mock upstream tests
```

Install development dependencies:

```bash
pip install -e ".[dev]"
```

Or, if you use `uv`:

```bash
uv run --extra dev python -m pytest --version
```

Run the full test suite:

```bash
pytest
```

With `uv`:

```bash
uv run --extra dev python -m pytest
```

Run unit tests only:

```bash
pytest tests/unit
```

Run E2E tests only:

```bash
pytest tests/e2e -m e2e
```

With `uv`:

```bash
uv run --extra dev python -m pytest tests/e2e -m e2e
```

### End-to-End Tests

E2E tests start real local services:

- a mock upstream API on a random `127.0.0.1` port
- a NyaProxy process on a random `127.0.0.1` port
- a temporary YAML config file that points NyaProxy to the mock upstream

The mock upstream records each received request, including path, method, body, and injected upstream key. Tests then send real HTTP requests through NyaProxy and assert externally visible behavior.

Current E2E coverage includes:

- credential injection and round-robin key rotation
- retry behavior that rotates to the next key after retryable status codes such as `429`
- path policy rejection before requests reach the upstream
- key rate-limit queueing
- streaming response forwarding
- request body substitution

`tests/e2e/test_providers.py` covers the main real-world uses. It starts NyaProxy from the example files in `configs/` and runs them against mock upstreams shaped like an OpenAI-compatible API and the NovelAI image API (`tests/e2e/mock_providers.py`). A change to an example config or to core proxy behavior should keep these passing.

Keep E2E tests focused. Prefer one test per user-visible proxy behavior. Do not duplicate unit-level assertions in E2E unless the behavior only appears when the proxy, config file, queue, and upstream server run together.

For coverage information:

```bash
pytest --cov=nya tests/ --cov-report=term
```

When running E2E tests, coverage from the NyaProxy subprocess is not included in the parent pytest coverage report unless subprocess coverage is explicitly configured. Treat E2E tests primarily as behavioral checks, not coverage boosters.

Our CI pipeline automatically runs tests across supported Python versions.

## Reporting Bugs

When reporting bugs, please use the GitHub issue tracker and include:

1. A clear, descriptive title
2. Steps to reproduce the issue
3. Expected behavior
4. Actual behavior
5. Environment details (OS, Python version, etc.)
6. Screenshots or logs if applicable

## Requesting Features

Feature requests are welcome! Please include:

1. A clear description of the problem you're trying to solve
2. The solution you'd like to see
3. Alternatives you've considered
4. Any additional context or screenshots

## Release Process

Our release process is fully automated using semantic-release:

1. Every pull request is tested by CI
2. When a pull request is merged to `main`, the CI/CD pipeline:
   - Runs tests and security scans
   - Calculates the next version based on commit messages
   - Creates a GitHub release with changelog
   - Publishes the package to PyPI
   - Builds and pushes Docker images

We follow [Semantic Versioning](https://semver.org/) for version numbers.

## Commit Message Format

We use the [Conventional Commits](https://www.conventionalcommits.org/) specification for commit messages, which helps with automated versioning:

- `feat: add new feature` (triggers a minor version bump)
- `fix: resolve bug` (triggers a patch version bump)
- `docs: update documentation` (no version bump)
- `refactor: improve code structure` (no version bump)
- `test: add tests` (no version bump)
- `chore: update dependencies` (no version bump)

Breaking changes should be noted with `BREAKING CHANGE:` in the commit message, which will trigger a major version bump.

---

Thank you for contributing to NyaProxy! Your time and expertise help make this project better for everyone.
