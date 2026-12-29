<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-dark.svg">
  <img src="https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/assets/brand/logo-horizontal-light.svg" alt="NyaProxy" width="320">
</picture>

**複数の API キーを、ひとつのエンドポイントの背後に。**<br>
キーで認証するあらゆる HTTP API に、ローテーション、レート制限、キューイング、フェイルオーバーを提供します。

[English](https://github.com/Nya-Foundation/NyaProxy/blob/main/README.md) ·
[中文](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_zh.md) ·
[日本語](https://github.com/Nya-Foundation/NyaProxy/blob/main/README_ja.md)

[![PyPI](https://img.shields.io/pypi/v/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Python](https://img.shields.io/pypi/pyversions/nya-proxy.svg)](https://pypi.org/project/nya-proxy/)
[![Docker pulls](https://img.shields.io/docker/pulls/k3scat/nya-proxy)](https://hub.docker.com/r/k3scat/nya-proxy)
[![Coverage](https://codecov.io/gh/Nya-Foundation/NyaProxy/branch/main/graph/badge.svg)](https://codecov.io/gh/Nya-Foundation/NyaProxy)
[![License](https://img.shields.io/github/license/Nya-Foundation/NyaProxy.svg)](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)

</div>

NyaProxy は、アプリケーションと上流 API の間に置くプロキシです。アプリケーションは
あなたが発行したキーで NyaProxy を呼び出し、NyaProxy はどのキーもクォータを超えない
ように上流キーをひとつ選んでリクエストを転送します。すべてのキーが使用中のときは、
リクエストは失敗せずにキューで待機します。

リクエストをそのまま転送するため、どの HTTP API でも使えます。OpenAI や OpenAI 互換の
プロバイダー、Gemini、NovelAI、社内サービスなどです。上流サービスの利用規約が認める
範囲でのみ使用してください。

- **キープール。** 5 種類の戦略のいずれかで、トラフィックを複数のキーに分散します。
- **レート制限。** 上流キー、API、クライアント IP、プロキシキーごとに制限できます。
  ひとつのキーに 40/m と 1000/d のような複数のウィンドウを同時に適用できます。
- **キューイング。** クォータを超えたリクエストはエラーにならず、優先度順に次の空き
  キーを待ちます。
- **フェイルオーバー。** 指定したステータスを受け取ると次のキーで再試行し、失敗した
  キーを一時的にローテーションから外します。
- **ポリシー。** パスとメソッドを許可または拒否し、条件付きルールで JSON リクエスト
  ボディを書き換えます。
- **ライブ設定。** ブラウザで設定を編集できます。変更は再起動なしで反映され、処理中の
  リクエストも中断されません。
- **可視化。** ダッシュボードと Prometheus の `/metrics` エンドポイント。

## クイックスタート

```bash
pip install nya-proxy
nyaproxy
```

初回起動時にカレントディレクトリへ初期の `config.yaml` を作成し、
`http://127.0.0.1:8080` で待ち受けます。`/config/ui` で設定を編集し、`/dashboard` で
トラフィックを確認できます。

Docker の場合は、`server.api_key` を設定した `config.yaml` を `./data` に置いてから
実行します。

```bash
docker run -d -p 8080:8080 -v "$PWD/data:/app" --user "$(id -u):$(id -g)" k3scat/nya-proxy
```

Docker Compose、リバースプロキシ、公開前に確認すべきセキュリティ設定については
[デプロイガイド](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md)
を参照してください。

## API を設定する

```yaml
server:
  api_key:
    - admin-key  # 最初のキーはダッシュボードと設定画面にも使えます
    - app-key    # それ以降のキーはプロキシ通信専用です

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

`/api/openai/chat/completions` へのリクエストは、2 つのキーのどちらかを付けて
`https://api.openai.com/v1/chat/completions` に転送されます。クライアント側で変えるのは
ベース URL とキーだけです。

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8080/api/openai", api_key="app-key")
```

OpenAI 互換プロバイダー、Gemini、NovelAI 向けの完全な設定例は
[configs/](https://github.com/Nya-Foundation/NyaProxy/tree/main/configs) にあります。

## ドキュメント

ドキュメントは英語です。

| ガイド | 内容 |
|---|---|
| [設定](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/configuration.md) | すべての設定項目、ルーティング、制限、再試行、エラーレスポンス |
| [デプロイ](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/deployment.md) | インストール、Docker、認証、設定の再読み込み、監視、セキュリティ |
| [ボディ置換](https://github.com/Nya-Foundation/NyaProxy/blob/main/docs/body-substitution.md) | JSON リクエストボディのフィールドを設定または削除するルール |

## プロジェクトの状態

NyaProxy は機能的に完成しており、メンテナンスモードにあります。バグ修正、
セキュリティ修正、依存関係の更新は続けますが、新機能の追加は予定していません。

NyaProxy は透過的なキープールプロキシであり、LLM ゲートウェイではありません。
トークンの集計、モデルルーティング、プロバイダー間のフォーマット変換、複数
インスタンスでのクラスタリングは対象外です。レート制限とキューはメモリ上に保持
されるため、キープールごとに 1 インスタンスで運用してください。

## コントリビューション

[CONTRIBUTING.md](https://github.com/Nya-Foundation/NyaProxy/blob/main/CONTRIBUTING.md)
を参照してください。質問やバグ報告は
[issue tracker](https://github.com/Nya-Foundation/NyaProxy/issues) または
[Nya Foundation Discord](https://discord.com/invite/pqxuEWEa8h) へどうぞ。

## ライセンス

[MIT](https://github.com/Nya-Foundation/NyaProxy/blob/main/LICENSE)
