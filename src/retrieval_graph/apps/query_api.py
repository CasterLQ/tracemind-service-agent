"""Run online query and conversation HTTP without task dispatch."""

from retrieval_graph.api.app import create_app

app = create_app(role="query")
