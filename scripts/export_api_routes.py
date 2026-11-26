"""Generate method-specific gateway routes from the query role's OpenAPI."""

import argparse
import json
import os
import re
from pathlib import Path


def render_caddy(routes):
    """Keep narrow method/template routes ahead of the management fallback."""
    sections = ["{\n\tadmin off\n\tauto_https disable_redirects\n}\n", "(api_proxy) {\n\trequest_body {\n\t\tmax_size 11MB\n\t}\n\theader Cache-Control no-store\n\treverse_proxy {args[0]} {\n\t\tflush_interval -1\n\t\ttransport http {\n\t\t\tresponse_header_timeout 200s\n\t\t}\n\t}\n}\n", "https://{$TRACEMIND_SITE_HOST:192.168.88.128}:8443 {\n\ttls internal\n\theader {\n\t\tX-Content-Type-Options nosniff\n\t\tReferrer-Policy no-referrer\n\t}\n\t@schema path /openapi.json\n\t@management path /api /api/* /health /docs /docs/* /redoc\n"]
    for method in sorted({item[0] for item in routes}):
        patterns = []
        for verb, path in routes:
            if verb == method:
                patterns.append("/".join("[^/]+" if part.startswith("{") else re.escape(part) for part in path.split("/")))
        sections.append(f"\t@query_{method.lower()} {{\n\t\tmethod {method}\n\t\tpath_regexp query_{method.lower()} ^({'|'.join(patterns)})$\n\t}}\n")
    sections.append("\troute {\n\t\thandle @schema {\n\t\t\treverse_proxy web:5173\n\t\t}\n")
    for method in sorted({item[0] for item in routes}):
        sections.append(f"\t\thandle @query_{method.lower()} {{\n\t\t\timport api_proxy query-api:8000\n\t\t}}\n")
    sections.append("\t\thandle @management {\n\t\t\timport api_proxy knowledge-api:8000\n\t\t}\n\t\thandle {\n\t\t\treverse_proxy web:5173\n\t\t}\n\t}\n}\n\nhttp://127.0.0.1:8080 {\n\trespond /ready \"ok\" 200\n}\n")
    return "\n".join(sections)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    from retrieval_graph.settings import Settings

    Settings.model_config["env_file"] = None
    for name in Settings.model_fields:
        os.environ.pop(name.upper(), None)
    from retrieval_graph.api.app import create_app

    root = Path(__file__).resolve().parents[1]
    schema = create_app(settings=Settings(_env_file=None), role="query").openapi()
    routes = sorted([method.upper(), path] for path, operations in schema["paths"].items() if path.startswith("/api/") for method in operations if method in {"get", "post", "put", "delete", "patch"})
    path = root / "frontend/server.mjs"
    text = path.read_text(encoding="utf-8")
    start = text.index("// BEGIN GENERATED QUERY ROUTES")
    end = text.index("// END GENERATED QUERY ROUTES", start)
    generated = text[:start] + "// BEGIN GENERATED QUERY ROUTES\nconst queryRoutes = " + json.dumps(routes, ensure_ascii=False, indent=2) + ";\n" + text[end:]
    caddy = root / "deploy/production/Caddyfile"
    if args.check:
        assert text == generated, "Node gateway query routes drifted"
        assert caddy.read_text(encoding="utf-8") == render_caddy(routes), "Caddy routes drifted"
    else:
        path.write_text(generated, encoding="utf-8")
        caddy.write_text(render_caddy(routes), encoding="utf-8")
    print(json.dumps({"query_operations": len(routes), "check": args.check}))


if __name__ == "__main__":
    main()
