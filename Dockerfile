# Build stage: install the locked dependencies and the project into /opt/venv.
FROM python:3.15-alpine AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

WORKDIR /src
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

# Dependency layer, cached until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY README.md LICENSE ./
COPY nya ./nya
RUN uv sync --frozen --no-dev --no-editable

# Runtime stage: Python, the venv, and a non-root user.
FROM python:3.15-alpine AS runtime

LABEL org.opencontainers.image.title="NyaProxy" \
      org.opencontainers.image.description="A lightweight API proxy that rotates a pool of upstream keys" \
      org.opencontainers.image.source="https://github.com/Nya-Foundation/NyaProxy" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Take OS security fixes released after the base image was built, and drop
# pip: nothing is installed at runtime, and image scanners report the
# libraries it vendors.
RUN apk upgrade --no-cache && \
    python -m pip uninstall -y pip

RUN addgroup -S nya && \
    adduser -S -G nya -s /sbin/nologin -h /app nya

COPY --from=builder /opt/venv /opt/venv

# /app holds config.yaml and the runtime state file; mount a directory here.
WORKDIR /app
RUN chown nya:nya /app
USER nya

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/health || exit 1

# 0.0.0.0 is needed inside a container; NyaProxy refuses to start on it until
# server.api_key is set in the mounted config.
ENTRYPOINT ["nyaproxy"]
CMD ["--config", "/app/config.yaml", "--host", "0.0.0.0"]
