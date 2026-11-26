"""Run the knowledge-management HTTP process independently."""

from retrieval_graph.api.app import create_app

app = create_app(role="knowledge")
