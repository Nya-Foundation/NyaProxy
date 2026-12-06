FROM python:3.13-alpine AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /src

COPY pyproject.toml README.md LICENSE ./
COPY nya ./nya
# pip is removed once it has done its job: the image never installs anything
# at runtime, and the libraries pip vendors are reported by image scanners.
RUN python -m pip install . && \
    python -m pip uninstall -y pip


FROM python:3.13-alpine AS runtime

LABEL org.opencontainers.image.description="NyaProxy: a lightweight API gateway with credential rotation" \
      org.opencontainers.image.source="https://github.com/Nya-Foundation/nyaproxy" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Take OS security fixes released after the base image was built.
RUN apk upgrade --no-cache && \
    python -m pip uninstall -y pip

RUN addgroup -S nya && \
    adduser -S -G nya -s /sbin/nologin -h /app nya && \
    mkdir -p /app && \
    chown nya:nya /app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
USER nya
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD wget -q -O - http://127.0.0.1:8080/health || exit 1

ENTRYPOINT ["nyaproxy"]
# 0.0.0.0 is needed inside a container; NyaProxy refuses to start on it until
# server.api_key is set in the mounted config.
CMD ["--config", "/app/config.yaml", "--host", "0.0.0.0"]
