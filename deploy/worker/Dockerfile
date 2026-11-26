FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY eval ./eval
COPY scripts ./scripts
RUN pip install --no-cache-dir uv==0.12.15 && uv sync --locked --no-dev --extra observability
RUN useradd --create-home --uid 10001 tracemind
USER tracemind
ENV LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
CMD ["/app/.venv/bin/python", "-m", "retrieval_graph.processing_worker"]
