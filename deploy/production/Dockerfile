FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY eval ./eval
COPY scripts ./scripts
COPY migrations ./migrations
COPY alembic.ini ./
RUN pip install --no-cache-dir uv==0.12.15 && uv sync --locked --no-dev --extra observability \
    && useradd --create-home --uid 10001 tracemind
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
EXPOSE 8000
CMD ["/app/.venv/bin/uvicorn", "retrieval_graph.apps.query_api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
