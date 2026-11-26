"""Capture offline API and SQL contracts without loading deployment credentials."""

import argparse
import inspect
import json
import os
import socket
import sys
from pathlib import Path
from unittest.mock import patch


def target_owner(path: str, method: str) -> str:
    """Classify every current route by its proposed process owner."""
    if not path.startswith('/api/'):
        return 'probes' if path == '/health' else 'web'
    if path.startswith('/api/auth/'):
        return 'knowledge-api'
    if path.startswith('/api/v2/knowledge-bases'):
        return 'knowledge-api'
    if path.startswith('/api/knowledge-bases'):
        if path.endswith('/admit'):
            return 'knowledge-api'
        if '/members' in path:
            return 'knowledge-api'
        if '/conversations' in path or '/handoffs' in path or path.endswith('/chat'):
            return 'query-api'
        if path.endswith('/service-access') or (path.endswith('/feedback') and method == 'POST'):
            return 'query-api'
        return 'knowledge-api'
    if path.startswith(('/api/chat', '/api/conversations', '/api/memor', '/api/support/')):
        return 'query-api'
    if path.startswith(('/api/documents', '/api/document-jobs')):
        return 'knowledge-api'
    raise ValueError('Unclassified route: ' + path)


def capture(output: Path) -> dict[str, int]:
    """Export declarations only; do not enter the application lifespan."""
    from retrieval_graph.settings import Settings

    # The app module has a module-level create_app(). Neutralize both dotenv and
    # inherited application variables before importing it, in this CLI process.
    Settings.model_config['env_file'] = None
    for name in Settings.model_fields:
        os.environ.pop(name.upper(), None)
    os.environ['LANGSMITH_TRACING'] = 'false'
    os.environ['LANGCHAIN_TRACING_V2'] = 'false'
    with patch.object(socket.socket, 'connect', side_effect=AssertionError('Offline capture forbids network')):
        from fastapi.routing import APIRoute

        from retrieval_graph.api.app import create_app
        from retrieval_graph.storage.models import Base

        app = create_app(settings=Settings(_env_file=None))
        schema = app.openapi()
        def flatten(items):
            for item in items:
                if isinstance(item, APIRoute):
                    yield item
                elif hasattr(item, 'original_router'):
                    # FastAPI 0.135+ retains lazily included routers here.
                    yield from flatten(item.original_router.routes)

        routes = []
        for route in flatten(app.routes):
            if not isinstance(route, APIRoute):
                continue
            for method in sorted(route.methods):
                operation = schema.get('paths', {}).get(route.path, {}).get(method.lower(), {})
                routes.append({
                    'method': method, 'path': route.path,
                    'target_owner': target_owner(route.path, method),
                    'endpoint': route.endpoint.__module__ + ':' + route.endpoint.__qualname__,
                    'source_line': inspect.getsourcelines(route.endpoint)[1],
                    'in_openapi': route.include_in_schema,
                    'declared_status': route.status_code or 200,
                    'schema_responses': sorted(operation.get('responses', {})),
                    'security': operation.get('security', []),
                    'request_body': operation.get('requestBody'),
                    'parameters': operation.get('parameters', []),
                })
        declared = {(p, method.upper()) for p, operations in schema['paths'].items() for method in operations if method in {'get', 'post', 'put', 'patch', 'delete', 'options', 'head'}}
        assert declared == {(r['path'], r['method']) for r in routes if r['in_openapi']}
        tables = {}
        for table in Base.metadata.sorted_tables:
            tables[table.name] = {
                'columns': [{
                    'name': c.name, 'type': str(c.type), 'nullable': c.nullable,
                    'primary_key': c.primary_key,
                    'foreign_keys': sorted(f.target_fullname for f in c.foreign_keys),
                } for c in table.columns],
                'constraints': sorted(str(c.name) for c in table.constraints if c.name),
                'indexes': sorted(i.name for i in table.indexes),
            }
        output.mkdir(parents=True, exist_ok=True)
        for name, data in [('openapi.json', schema), ('routes.json', routes), ('sql-schema.json', tables)]:
            (output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'routes': len(routes), 'openapi_paths': len(schema['paths']), 'tables': len(tables)}


def main() -> None:
    """Write the explicitly selected contract directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    sys.stdout.write(json.dumps(capture(args.output)) + '\n')


if __name__ == '__main__':
    main()
