FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip wheel --wheel-dir /wheels .


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system --gid 10001 steelhead \
    && useradd --system --uid 10001 --gid steelhead --home-dir /data --shell /usr/sbin/nologin steelhead \
    && mkdir -p /data \
    && chown -R steelhead:steelhead /data

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels steelhead-memory \
    && rm -rf /wheels

USER steelhead
WORKDIR /data

EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import socket; s=socket.create_connection(('127.0.0.1', 8787), 2); s.close()"]

ENTRYPOINT ["steelhead-mcp"]
CMD ["--home", "/data", "--transport", "http", "--host", "0.0.0.0", "--port", "8787"]
