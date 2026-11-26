"""Assign HTTP methods and complete paths to independently owned API roles."""

import re


def route_role(method: str, path: str) -> str:
    """Resolve narrow management exceptions before overlapping query prefixes."""
    if path.startswith("/api/v2/") or path.startswith("/api/auth/"):
        return "knowledge"
    if method == "POST" and re.fullmatch(r"/api/knowledge-bases/[^/]+/versions/[^/]+/graph/(query|evidence)", path):
        return "query"
    if re.fullmatch(r"/api/knowledge-bases/[^/]+/handoffs/[^/]+/admit", path):
        return "knowledge"
    if re.fullmatch(r"/api/knowledge-bases/[^/]+/members/[^/]+/service-access", path):
        return "knowledge"
    if re.fullmatch(r"/api/knowledge-bases/[^/]+/feedback", path):
        return "query" if method == "POST" else "knowledge"
    if re.match(r"^/api/knowledge-bases/[^/]+/(chat|conversations|handoffs|service-access)(/|$)", path):
        return "query"
    if re.match(r"^/api/(chat|conversations|memories|memory|support)(/|$)", path):
        return "query"
    return "knowledge"
