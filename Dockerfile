# syntax=docker/dockerfile:1.7
FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project --extra local --extra agent --extra queue
COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --extra local --extra agent --extra queue

FROM python:3.14-slim
RUN useradd --create-home --uid 10001 contextly
WORKDIR /app
COPY --from=build --chown=contextly:contextly /app /app
COPY --chown=contextly:contextly profiles ./profiles
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    LOG_FORMAT=json \
    CHROMA_PATH=/data/chroma \
    UPLOAD_DIR=/data/uploads \
    QUERY_LOG_PATH=/data/logs/queries.jsonl
RUN mkdir -p /data && chown contextly:contextly /data
USER contextly
VOLUME ["/data", "/home/contextly/.cache/contextly"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"
CMD ["contextly", "serve", "--host", "0.0.0.0", "--port", "8000"]
