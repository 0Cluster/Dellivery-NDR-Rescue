from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

logger = logging.getLogger(__name__)

# Packaged UI build lives beside the backend package so Railway can deploy a
# single service (API + SPA) with the backend/ root directory. Override with
# FRONTEND_DIST_DIR for multi-stage builds or local experiments.
PACKAGED_FRONTEND_DIR = Path(__file__).resolve().parent / "static"

_RESERVED_EXACT = {"health", "openapi.json"}
_RESERVED_PREFIXES = ("api/", "webhooks/", "docs/", "redoc/")


def resolve_frontend_dir(configured_dir: str = "") -> Path | None:
    candidate = Path(configured_dir).expanduser() if configured_dir else PACKAGED_FRONTEND_DIR
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate.resolve()
    return None


def _index_response(static_dir: Path) -> FileResponse:
    return FileResponse(
        static_dir / "index.html",
        media_type="text/html",
        headers={"Cache-Control": "no-cache"},
    )


def mount_frontend(app: FastAPI, configured_dir: str = "") -> Path | None:
    """Serve the built React SPA from the same origin as the FastAPI routes.

    API/webhook paths keep their own handlers (registered before this catch-all);
    unknown paths under those reserved namespaces still return JSON 404 instead
    of index.html. Client-side routes such as /ops and /chat/:awb fall back to
    index.html so browser refreshes work.
    """
    static_dir = resolve_frontend_dir(configured_dir)
    if static_dir is None:
        logger.info("Frontend build not found; serving API routes only")
        return None

    attrs: dict[str, Any] = {"include_in_schema": False}

    @app.get("/", **attrs)
    async def serve_frontend_root() -> FileResponse:
        return _index_response(static_dir)

    @app.get("/{full_path:path}", **attrs)
    async def serve_frontend(full_path: str) -> FileResponse:
        normalized = full_path.lstrip("/")
        if normalized in _RESERVED_EXACT or normalized.startswith(_RESERVED_PREFIXES):
            raise HTTPException(status_code=404, detail="Not Found")

        if normalized:
            candidate = (static_dir / normalized).resolve()
            try:
                candidate.relative_to(static_dir)
            except ValueError:
                raise HTTPException(status_code=404, detail="Not Found") from None
            if candidate.is_file():
                media_type, _ = mimetypes.guess_type(candidate.name)
                headers = (
                    {"Cache-Control": "public, max-age=31536000, immutable"}
                    if normalized.startswith("assets/")
                    else {"Cache-Control": "no-cache"}
                )
                return FileResponse(candidate, media_type=media_type, headers=headers)

            # A missing file (e.g. stale hashed asset) must be a 404, not HTML.
            if Path(normalized).suffix:
                raise HTTPException(status_code=404, detail="Not Found")

        return _index_response(static_dir)

    return static_dir
