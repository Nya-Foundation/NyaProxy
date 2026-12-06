# Configuration

NyaProxy reads one YAML file. It is validated when the service starts and on
every change; a file with an unknown key or an invalid value is rejected with
the path of each problem.

```bash
nyaproxy --config config.yaml --check-config   # validate and exit
```

For completion and inline validation in an editor, start the file with:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/Nya-Foundation/NyaProxy/main/nya/schema.json
```

## Structure

```yaml
server:            # the service itself: client keys, logging, CORS
default_settings:  # values every API inherits
apis:              # one block per upstream API
  <name>:
```

Only `apis` is required. An API takes every policy setting from
`default_settings` and overrides what it sets itself. Mappings merge key by
key; lists are replaced whole.

## Routing

A request to `/api/<name>/<path>` goes to `<endpoint>/<path>`, with the query
string unchanged. `<name>` is the API's key under `apis` or one of its
`aliases`.

```yaml
apis:
  openai:
    name: OpenAI
    endpoint: https://api.openai.com/v1
    aliases: [oai]
```

`POST /api/oai/chat/completions` becomes
`POST https://api.openai.com/v1/chat/completions`.

The request body and headers are forwarded as they are, with these exceptions:

- The client's `Authorization` header authenticates it to NyaProxy and is
  never sent upstream.
- Headers that describe the client's connection (`Host`, `X-Forwarded-*`,
  hop-by-hop headers) are replaced or dropped.
- The headers under `headers` are added, overriding any the client sent.

Responses are returned unchanged. Streamed responses, such as server-sent
events, are relayed as they arrive. Redirects are followed by NyaProxy.

## Credentials

`headers` are templates. `${{name}}` is replaced with a value from
`variables.name`.

```yaml
apis:
  vendor:
    name: Vendor API
    endpoint: https://api.vendor.example
    key_variable: tokens
    headers:
      X-Api-Token: "${{tokens}}"
      X-Region: "${{regions}}"
    variables:
      tokens: [token-1, token-2, token-3]
      regions: [eu, us]
```

`key_variable` names the variable that holds the key pool; it defaults to
`keys`. Keys are chosen by the load balancer and are subject to rate limits,
cool-downs, and quarantine. Any other variable gets a random value from its
list on each request.

## Server settings

| Setting | Default | Meaning |
|---|---|---|
| `api_key` | none | A key, or a list of keys, that clients must send. The first is the master key, which also opens the dashboard and config UI. Unset disables authentication |
| `logging.enabled` | `true` | Write logs to the console and the log file |
| `logging.level` | `info` | `debug`, `info`, `warning`, or `error` |
| `logging.log_file` | `app.log` | Rotated at 10 MB, five files kept |
| `dashboard.enabled` | `true` | Serve the dashboard at `/dashboard` |
| `trusted_proxies` | `[]` | Addresses or CIDR ranges of reverse proxies whose client-IP headers are trusted |
| `cors.allow_origins` | `["*"]` | Origins allowed to call from a browser |
| `cors.allow_credentials` | `false` | Cannot be combined with a wildcard origin |
| `cors.allow_methods` | `GET, POST, PUT, DELETE, OPTIONS` | |
| `cors.allow_headers` | `Content-Type, Authorization` | Use `["*"]` for SDKs that send extra headers |
| `proxy.enabled` | `false` | Send upstream requests through an outbound proxy |
| `proxy.address` | none | For example `socks5://user:pass@host:1080` |

Changes to `cors`, `proxy`, and `dashboard` take effect on the next restart.
Everything else applies immediately.

## API settings

Required for each API:

| Setting | Meaning |
|---|---|
| `name` | Display name |
| `endpoint` | Upstream base URL |
| `headers` | Header templates sent upstream |
| `variables` | Values for the templates, including the key pool |

Optional, and inheritable from `default_settings` except for `aliases` and
`key_weights`:

| Setting | Default | Meaning |
|---|---|---|
| `aliases` | `[]` | Extra route names for this API |
| `key_variable` | `keys` | The variable that holds the key pool |
| `load_balancing_strategy` | `round_robin` | See [Load balancing](#load-balancing) |
| `key_weights` | `[]` | One weight per key, for the `weighted` strategy |
| `key_concurrency` | `true` | `false` gives each key one request at a time |
| `randomness` | `0` | Random delay before each request, up to this many seconds |
| `allowed_methods` | all | Other methods are refused with `405` |
| `allowed_paths` | disabled | See [Request policy](#request-policy) |
| `rate_limit` | disabled | See [Rate limits](#rate-limits) |
| `queue` | | See [Queue](#queue) |
| `retry` | enabled | See [Retries](#retries) |
| `key_blocking` | disabled | See [Key quarantine](#key-quarantine) |
| `timeouts.request_timeout_seconds` | `300` | Time allowed for a request, including its wait in the queue |
| `request_body_substitution` | disabled | See [Body substitution](body-substitution.md) |

## Load balancing

| Strategy | Picks |
|---|---|
| `round_robin` | Each key in turn |
| `random` | Any key |
| `least_requests` | The key that has served the fewest requests |
| `fastest_response` | The key with the lowest recent average response time |
| `weighted` | Keys in proportion to `key_weights` |

```yaml
load_balancing_strategy: weighted
key_weights: [3, 1, 1]  # the first key takes three fifths of the traffic
```

A key that is rate-limited, cooling down, quarantined, or busy is skipped.

## Rate limits

```yaml
rate_limit:
  enabled: true
  endpoint_rate_limit: 5000/d       # the API as a whole
  key_rate_limit: 60/m              # each upstream key
  ip_rate_limit: 1000/d             # each client IP
  user_rate_limit: 1000/d           # each proxy key
  rate_limit_paths: ["/chat/*"]     # default: every path
```

A limit is `<count>/<unit>` with a unit of `s`, `m`, `h`, or `d`, or
`<count>/<n><unit>` for longer windows: `1/15s` is one request every fifteen
seconds. `"0"` means unlimited.

To hold a key to several windows at once, use `key_rate_limits` in place of
`key_rate_limit`:

```yaml
key_rate_limits: ["40/m", "1000/d"]
```

`rate_limit_paths` lists the paths the limits apply to, either exact or
ending in `*` to match a prefix. Other paths are forwarded without counting.

What happens over the limit depends on whose limit it is:

- **Key and API limits** protect the upstream. The request waits in the queue
  until a key is free.
- **IP and proxy-key limits** protect you from one client. The request waits
  if the limit resets within the queue's expiry time; otherwise it is refused
  with `429` and a `Retry-After` header.

## Queue

```yaml
queue:
  max_size: 200        # waiting requests per API; beyond this, 503
  max_workers: 10      # requests sent upstream at once, per API
  expiry_seconds: 300  # longest wait before 504
```

Requests are served in order of arrival, with two exceptions: retries go
first, and requests made with the master key go ahead of other new requests.

## Retries

```yaml
retry:
  enabled: true
  attempts: 3
  retry_after_seconds: 1
  retry_status_codes: [429, 500, 502, 503, 504]
  retry_request_methods: [GET, POST, PUT, DELETE, PATCH]
```

When the upstream answers with one of `retry_status_codes`, the key that was
used rests for `retry_after_seconds` and the request is sent again with
another key, after a delay of about the same length. `attempts` counts every
try, the first included. Other traffic is not held up while a request waits
to be retried.

If every attempt fails, the client receives `429`. A connection failure is
not retried and returns `502`.

## Key quarantine

```yaml
key_blocking:
  enabled: true
  status_codes: [401, 403]
  duration_seconds: 300
```

A key that receives one of these statuses is taken out of rotation for
`duration_seconds`, which keeps a revoked or exhausted key from failing
request after request. The response that triggered it still goes to the
client; add the status to `retry_status_codes` as well if the request should
be retried on another key.

## Request policy

```yaml
allowed_methods: [GET, POST]
allowed_paths:
  enabled: true
  mode: whitelist   # or blacklist
  paths: ["/chat/*", "/models"]
```

Paths are matched against the part of the URL after the API name, exactly or
by prefix when the pattern ends in `*`. A request that is not allowed is
refused, with `405` for the method or `403` for the path, before it reaches
the upstream or counts against a limit.

## Error responses

Errors that NyaProxy produces itself have a JSON body of the form
`{"error": "NyaProxy: ..."}`. Everything else is the upstream's own response.

| Status | Cause |
|---|---|
| `403` | Missing or wrong proxy key, or a path that `allowed_paths` refuses |
| `404` | No API with that name or alias |
| `405` | Method not in `allowed_methods` |
| `429` | The client's IP or proxy-key limit is exhausted, or every retry failed |
| `502` | The upstream could not be reached |
| `503` | The API's queue is full |
| `504` | The request expired in the queue, or the upstream did not answer in time |

## Examples

[configs/](https://github.com/Nya-Foundation/NyaProxy/tree/main/configs) has
a complete file for OpenAI-compatible providers, for Gemini, and for NovelAI.
Each sets only what differs from the defaults above.
