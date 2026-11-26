"""Serve a fixed, same-origin workbench without exposing filesystem paths."""

from importlib.resources import files

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

ASSETS = {
    "app.js": "text/javascript",
    "state.mjs": "text/javascript",
    "styles.css": "text/css",
    "mark.svg": "image/svg+xml",
    "stream.mjs": "text/javascript",
    "workbench.js": "text/javascript",
    "workbench.css": "text/css",
}
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
}


def register_workbench(app: FastAPI) -> None:
    """Expose only known package resources; API authentication remains independent."""
    if not files("retrieval_graph").joinpath("web", "workbench.html").is_file():
        raise RuntimeError(
            "LEGACY_WEB_ENABLED requires the frozen source-checkout web assets; "
            "the backend wheel does not contain a frontend. Start the independent web service."
        )

    def resource(name: str, media_type: str) -> Response:
        return Response(
            files("retrieval_graph").joinpath("web", name).read_bytes(),
            media_type=media_type,
            headers=HEADERS,
        )

    @app.get("/", include_in_schema=False)
    async def index() -> Response:
        return resource("workbench.html", "text/html")

    @app.get("/legacy", include_in_schema=False)
    async def legacy() -> Response:
        """Keep the original non-streaming workbench available during migration."""
        return resource("index.html", "text/html")

    @app.get("/assets/{asset}", include_in_schema=False)
    async def asset(asset: str) -> Response:
        if asset not in ASSETS:
            raise HTTPException(404)
        return resource(asset, ASSETS[asset])
