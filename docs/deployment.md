# Deployment

## Install

```bash
pip install nya-proxy
nyaproxy --config config.yaml
```

NyaProxy needs Python 3.11 or later. Without `--config` it uses `config.yaml`
in the current directory, and creates a starter file there on the first run.

| Flag | Meaning |
|---|---|
| `--config`, `-c` | Path to the configuration file. Environment: `CONFIG_PATH` |
| `--host`, `-H` | Address to listen on, `127.0.0.1` by default. Environment: `SERVER_HOST` |
| `--port`, `-p` | Port to listen on, `8080` by default. Environment: `SERVER_PORT` |
| `--check-config` | Validate the configuration and exit |
| `--allow-unauthenticated` | Listen on a public address with no `server.api_key` set |
| `--remote-url`, `-r` | Read the configuration from a [Nacho](https://github.com/Nya-Foundation/nacho) server instead of a file |
| `--remote-api-key`, `-k` | Key for that server |
| `--remote-app-name`, `-a` | Name of the configuration on that server |
| `--version` | Print the version and exit |

## Docker

The image is published as `k3scat/nya-proxy` and
`ghcr.io/nya-foundation/nyaproxy`, for amd64 and arm64.

```bash
mkdir data
cp configs/openai.yaml data/config.yaml   # set server.api_key and your keys

docker run -d --name nyaproxy \
  -p 127.0.0.1:8080:8080 \
  -v "$PWD/data:/app" \
  --user "$(id -u):$(id -g)" \
  k3scat/nya-proxy
```

With Docker Compose, use the
[compose.yml](https://github.com/Nya-Foundation/NyaProxy/blob/main/compose.yml)
from the repository and run `docker compose up -d`.

Three things to know:

- **Mount a directory, not the file.** The config UI saves by renaming a new
  file over the old one, which fails on a file that is mounted by itself. The
  directory also holds the state file described under [Restarts](#restarts).
- **Run as your own user.** The image's built-in user cannot write to a
  directory you own. `--user` is unnecessary on Docker Desktop, which maps
  ownership for you.
- **Set a key first.** The container listens on all interfaces, and NyaProxy
  will not start there until `server.api_key` is set.

## Authentication

| Path | Requires | Purpose |
|---|---|---|
| `/api/<name>/...` | Any configured key | Proxied requests |
| `/info` | Any configured key | Version and the list of APIs |
| `/metrics` | Any configured key | Prometheus metrics |
| `/dashboard` | Master key | Traffic, key usage, and queues |
| `/config/ui` | Master key | Configuration editor |
| `/health` | Nothing | Liveness check |

Clients send a key as `Authorization: Bearer <key>`. The master key is the
first entry of `server.api_key`; give applications the other entries, which
cannot open the dashboard or change the configuration.

In a browser, the dashboard and editor ask for the master key once and
exchange it for a session cookie that lasts two hours. The key itself is not
stored in the browser. Sessions end when NyaProxy restarts or the keys change.

With no `server.api_key`, every path is open to anyone who can reach the
port. NyaProxy therefore listens only on `127.0.0.1` by default and refuses
any other address until a key is set.

## Behind a reverse proxy

Terminate TLS in a reverse proxy and keep NyaProxy on a loopback or private
address. Two things need care:

- **Client addresses.** Per-IP limits use the address of the connecting peer,
  which behind a proxy is the proxy itself. List the proxy's address under
  `server.trusted_proxies` and NyaProxy will take the client address from
  `X-Forwarded-For` or `X-Real-IP` instead. From any other peer those headers
  are ignored, so a client cannot claim an address.
- **Streaming and WebSockets.** Turn off response buffering so streamed
  responses arrive as they are produced, and forward WebSocket upgrades for
  the configuration editor.

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_buffering off;
    proxy_read_timeout 600s;
}
```

## Changing the configuration

Changes saved in the editor at `/config/ui` apply at once. New requests use
the new settings; requests already in flight finish under the old ones. An
invalid change is refused and the running settings stay in place.

After editing the file by hand, send `SIGHUP` to load it:

```bash
kill -HUP <pid>
docker kill -s HUP nyaproxy
```

`server.cors`, `server.proxy`, and `server.dashboard` are read once at
startup and need a restart.

## Restarts

On shutdown NyaProxy writes `.nya_state.json` next to the configuration file,
and reads it on the next start. It holds the rate-limit windows and the keys
that are cooling down or quarantined, so a restart or an upgrade does not
hand out a fresh allowance. Queued requests and metrics are not kept.

Limits, queues, and metrics live in the memory of one process. Run a single
instance per pool of keys: two instances would each enforce the full limit.

## Monitoring

`/health` answers `200` while the service is up, and the container image uses
it for its health check.

`/metrics` serves request counts, response statuses, latency histograms,
queue and rate-limit activity, and per-key usage in the Prometheus format.
Keys are masked.

```yaml
scrape_configs:
  - job_name: nyaproxy
    static_configs:
      - targets: ["127.0.0.1:8080"]
    authorization:
      credentials: app-key
```

Logs go to the console and to `server.logging.log_file`. At the `debug` level
they include request and response headers with credentials masked, and the
body of requests the upstream rejected.

## Security checklist

- Set `server.api_key`, and hand applications a key other than the first.
- Keep upstream keys in the configuration file only, and restrict who can
  read it.
- Leave `server.trusted_proxies` empty unless a proxy you control is in front.
- Narrow `server.cors.allow_origins` when browsers call the service.
- Use `allowed_paths` and `allowed_methods` to expose only what clients need.
- Serve it over TLS when it is reachable beyond the local machine.
