<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-dark.svg">
  <img src="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-light.svg" alt="NyaProxy" width="320">
</picture>

**One endpoint in front of a pool of API keys.**<br>
Rotation, rate limits, queueing, and failover for any HTTP API that authenticates with a key.

[English](https://github.com/Nya-Foundation/NyaProxy/blob/main/README.md) ·
[中文](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_zh.md) ·
[日本語](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_ja.md)

[![PyPI](https://img.shields.io/pypi/v/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Python](https://img.shields.io/pypi/pyversions/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Docker pulls](https://img.shields.io/docker/pulls/k3scat/nya-proxy)](https://hub.docker.com/r/k3scat/nya-proxy)
[![Coverage](https://codecov.io/gh/Nya-Foundation/NyaProxy/branch/main/graph/badge.svg)](https://codecov.io/gh/Nya-Foundation/NyaProxy)
[![License](https://img.shields.io/github/license/Nya-Foundation/NyaProxy.svg)](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)

</div>

NyaProxy sits between your applications and an upstream API. Applications
call it with a key you issue; it forwards each request with one of your
upstream keys, chosen so that no key exceeds its quota. When every key is
busy, requests wait in a queue instead of failing.

It forwards requests as they are, so it works with any HTTP API: OpenAI and
OpenAI-compatible providers, Gemini, NovelAI, or an internal service. Use it
only with credentials and traffic the upstream's terms allow.

- **Key pool.** Spread traffic over many keys with one of five strategies.
- **Rate limits.** Per upstream key, per API, per client IP, and per proxy
  key. A key can carry several windows at once, such as 40/m and 1000/d.
- **Queueing.** Requests over quota wait for the next free key, in priority
  order, instead of returning an error.
- **Failover.** Retry on the statuses you choose with the next key, and take a
  failing key out of rotation for a while.
- **Policy.** Allow or block paths and methods, and rewrite JSON request
  bodies with conditional rules.
- **Live configuration.** Edit settings in the browser; changes apply without
  a restart and without dropping requests in flight.
- **Visibility.** A dashboard and a Prometheus `/metrics` endpoint.

## Quick start

```bash
pip install nya-proxy
nyaproxy
```

The first run writes a starter `config.yaml` to the current directory and
listens on `http://127.0.0.1:8080`. Open `/config/ui` to edit the
configuration and `/dashboard` to watch traffic.

With Docker, put a `config.yaml` that sets `server.api_key` in `./data`, then:

```bash
docker run -d -p 8080:8080 -v "$PWD/data:/app" --user "$(id -u):$(id -g)" k3scat/nya-proxy
```

See [Deployment](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md)
for Docker Compose, reverse proxies, and the security settings to review
before exposing the service.

## Configure an API

```yaml
server:
  api_key:
    - admin-key  # the first key also opens the dashboard and config UI
    - app-key    # further keys are for proxy traffic only

apis:
  openai:
    name: OpenAI
    endpoint: https://api.openai.com/v1
    headers:
      Authorization: "Bearer ${{keys}}"
    variables:
      keys:
        - sk-first-upstream-key
        - sk-second-upstream-key
    rate_limit:
      enabled: true
      key_rate_limit: 60/m
```

A request to `/api/openai/chat/completions` is forwarded to
`https://api.openai.com/v1/chat/completions` with one of the two keys. A
client only changes its base URL and its key:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8080/api/openai", api_key="app-key")
```

Complete examples for OpenAI-compatible providers, Gemini, and NovelAI are in
[configs/](https://github.com/Nya-Foundation/NyaProxy/tree/main/configs).

## Documentation

| Guide | Covers |
|---|---|
| [Configuration](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/configuration.md) | Every setting, how requests are routed, limits, retries, and error responses |
| [Deployment](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md) | Installing, Docker, authentication, reloading, monitoring, security |
| [Body substitution](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/body-substitution.md) | Rules that set or remove fields in JSON request bodies |

## Project status

NyaProxy is feature-complete and in maintenance mode. It receives bug fixes,
security fixes, and dependency updates; new features are not planned.

It is a transparent key-pool proxy and deliberately not an LLM gateway: token
accounting, model routing, translation between provider formats, and
multi-instance clustering are out of scope. Rate limits and queues live in
memory, so run one instance per pool of keys.

## Contributing

See [CONTRIBUTING.md](https://github.com/Nya-Foundation/NyaProxy/blob/main/CONTRIBUTING.md).
Questions and bug reports go to the
[issue tracker](https://github.com/Nya-Foundation/NyaProxy/issues) or the
[Nya Foundation Discord](https://discord.com/invite/pqxuEWEa8h).

## License

[MIT](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)
