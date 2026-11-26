"""Guard the checked-in frontend contract against undeclared API drift."""

import json
from pathlib import Path

from retrieval_graph.api.app import create_app
from retrieval_graph.settings import Settings


def test_frontend_openapi_snapshot_matches_current_api():
    """Require an explicit frontend contract update when the API schema changes."""
    root = Path(__file__).resolve().parents[2]
    expected = json.loads((root / 'frontend/contracts/openapi.json').read_text(encoding='utf-8'))
    assert create_app(settings=Settings(_env_file=None)).openapi() == expected
