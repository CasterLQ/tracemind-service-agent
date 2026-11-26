"""Serve the real API with explicit isolated dependencies for R1 browser checks.

Source-checkout tooling only. No production Mock flag, Celery or real-model proof.
"""

import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path

from retrieval_graph.settings import Settings

# Neutralize inherited deployment configuration before importing the app module.
Settings.model_config['env_file'] = None
for field in Settings.model_fields:
    os.environ.pop(field.upper(), None)
os.environ['LANGSMITH_TRACING'] = 'false'
os.environ['LANGCHAIN_TRACING_V2'] = 'false'

import uvicorn
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from retrieval_graph.api.app import create_app
from retrieval_graph.auth_service import AuthService
from retrieval_graph.ingest_jobs import IngestJobs
from retrieval_graph.services import RagRuntime
from retrieval_graph.storage.models import Base
from retrieval_graph.storage.sql import MetadataStore


async def main(folder: Path, port: int) -> None:
    """Keep every fixture record in a new local evidence directory."""
    root = Path(__file__).resolve().parents[2]
    folder = folder.resolve()
    if not folder.is_relative_to(root / 'private-evidence'):
        raise ValueError('Use a new private-evidence subdirectory')
    folder.mkdir(parents=True, exist_ok=False)
    spec = importlib.util.spec_from_file_location('r1_fixtures', root / 'tests/unit_tests/conftest.py')
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    settings = Settings(_env_file=None, mysql_dsn=SecretStr(f'sqlite+aiosqlite:///{folder / "metadata.db"}'),
        embedding_model='synthetic', embedding_dimension=4, embedding_base_url='https://embedding.invalid/v1',
        embedding_api_key=SecretStr('synthetic'), chat_model='synthetic', chat_base_url='https://chat.invalid/v1',
        chat_api_key=SecretStr('synthetic'), auth_mode='session', async_ingest_enabled=True)
    metadata = MetadataStore(settings)
    async with metadata.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    provider = fixtures.FakeProvider()

    async def delayed_answer():
        await asyncio.sleep(18)  # Allows a real browser to disconnect/reconnect progress.

    provider.before_answer = delayed_answer
    runtime = RagRuntime(settings, metadata, fixtures.FakeVectors(), provider, checkpointer=InMemorySaver())

    class LocalJobs(IngestJobs):
        async def _loop(self):
            while True:
                for job in await self.store.dispatch_candidates():
                    await self.execute(job)
                await asyncio.sleep(0.3)

    runtime.ingest_jobs = LocalJobs(runtime)
    await AuthService(metadata).provision('r1_demo', 'R1-Synthetic-Only-2026!')
    manual = '# R1 Synthetic Manual\nDemo pump E07 means filter blocked. Stop the pump before inspecting the filter.\n'
    (folder / 'r1-manual.md').write_text(manual, encoding='utf-8')
    await runtime.ingest('r1_demo', 'r1-historical.txt', manual.encode())
    app = create_app(runtime=runtime)
    rows = []

    class Observed:
        async def __call__(self, scope, receive, send):
            async def record(message):
                if scope['type'] == 'http' and message['type'] == 'http.response.start':
                    headers = dict(scope.get('headers', []))
                    rows.append({'method':scope['method'], 'path':scope['path'], 'status':message['status'],
                        'idempotency_present':b'idempotency-key' in headers,
                        'event_cursor':headers.get(b'last-event-id', b'').decode()})
                    (folder / 'requests.json').write_text(json.dumps(rows, indent=2), encoding='utf-8')
                await send(message)
            await app(scope, receive, record)

    config = uvicorn.Config(Observed(), host='127.0.0.1', port=port, access_log=False, log_level='warning')
    await uvicorn.Server(config).serve()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18081)
    args = parser.parse_args()
    asyncio.run(main(args.folder, args.port))
