<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-dark.svg">
  <img src="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-light.svg" alt="NyaProxy" width="320">
</picture>

**一个入口，背后是一组 API 密钥。**<br>
为任何使用密钥认证的 HTTP API 提供密钥轮换、速率限制、排队与故障转移。

[English](https://github.com/Nya-Foundation/NyaProxy/blob/main/README.md) ·
[中文](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_zh.md) ·
[日本語](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_ja.md)

[![PyPI](https://img.shields.io/pypi/v/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Python](https://img.shields.io/pypi/pyversions/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Docker pulls](https://img.shields.io/docker/pulls/k3scat/nya-proxy)](https://hub.docker.com/r/k3scat/nya-proxy)
[![Coverage](https://codecov.io/gh/Nya-Foundation/NyaProxy/branch/main/graph/badge.svg)](https://codecov.io/gh/Nya-Foundation/NyaProxy)
[![License](https://img.shields.io/github/license/Nya-Foundation/NyaProxy.svg)](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)

</div>

NyaProxy 位于你的应用与上游 API 之间。应用使用你签发的密钥调用它；它为每个请求
选择一个上游密钥并转发，保证任何密钥都不会超出配额。当所有密钥都在忙时，请求会
进入队列等待，而不是直接失败。

它按原样转发请求，因此适用于任何 HTTP API：OpenAI 及兼容 OpenAI 的服务商、
Gemini、NovelAI，或内部服务。请仅在上游服务条款允许的范围内使用。

- **密钥池。** 用五种策略之一把流量分散到多个密钥上。
- **速率限制。** 可按上游密钥、API、客户端 IP 和代理密钥分别限制。一个密钥可以
  同时受多个时间窗口约束，例如 40/m 和 1000/d。
- **排队。** 超出配额的请求按优先级等待下一个可用密钥，而不是返回错误。
- **故障转移。** 遇到指定状态码时换用下一个密钥重试，并让出错的密钥暂时退出轮换。
- **策略。** 允许或禁止路径和方法，并用条件规则改写 JSON 请求体。
- **实时配置。** 在浏览器中修改设置；改动无需重启即可生效，也不会中断进行中的请求。
- **可观测性。** 仪表盘和 Prometheus `/metrics` 端点。

## 快速开始

```bash
pip install nya-proxy
nyaproxy
```

首次运行会在当前目录生成一份初始 `config.yaml`，并监听 `http://127.0.0.1:8080`。
打开 `/config/ui` 编辑配置，打开 `/dashboard` 查看流量。

使用 Docker 时，先把设置了 `server.api_key` 的 `config.yaml` 放进 `./data`，然后运行：

```bash
docker run -d -p 8080:8080 -v "$PWD/data:/app" --user "$(id -u):$(id -g)" k3scat/nya-proxy
```

Docker Compose、反向代理以及对外开放前需要检查的安全设置，见
[部署指南](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md)。

## 配置一个 API

```yaml
server:
  api_key:
    - admin-key  # 第一个密钥同时用于登录仪表盘和配置界面
    - app-key    # 其余密钥只能用于代理请求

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

发往 `/api/openai/chat/completions` 的请求会带上两个密钥之一，转发到
`https://api.openai.com/v1/chat/completions`。客户端只需修改基础 URL 和密钥：

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8080/api/openai", api_key="app-key")
```

兼容 OpenAI 的服务商、Gemini 和 NovelAI 的完整示例见
[configs/](https://github.com/Nya-Foundation/NyaProxy/tree/main/configs)。

## 文档

文档为英文。

| 指南 | 内容 |
|---|---|
| [配置](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/configuration.md) | 全部设置项、请求路由、限流、重试与错误响应 |
| [部署](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md) | 安装、Docker、认证、重载配置、监控与安全 |
| [请求体替换](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/body-substitution.md) | 在 JSON 请求体中设置或删除字段的规则 |

## 项目状态

NyaProxy 功能已完备，处于维护模式：会继续修复缺陷和安全问题、更新依赖，但不计划
增加新功能。

它是一个透明的密钥池代理，并非 LLM 网关：令牌计量、模型路由、不同服务商格式之间
的转换以及多实例集群都不在范围之内。速率限制和队列保存在内存中，因此每组密钥
请只运行一个实例。

## 参与贡献

请阅读 [CONTRIBUTING.md](https://github.com/Nya-Foundation/NyaProxy/blob/main/CONTRIBUTING.md)。
问题与缺陷报告请提交到
[issue tracker](https://github.com/Nya-Foundation/NyaProxy/issues)，或前往
[Nya Foundation Discord](https://discord.com/invite/pqxuEWEa8h)。

## 许可证

[MIT](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)
