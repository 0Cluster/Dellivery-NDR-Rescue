from __future__ import annotations

import re

import httpx

from app.frontend import PACKAGED_FRONTEND_DIR, resolve_frontend_dir
from app.main import create_app


async def test_single_origin_serves_spa_routes_and_assets():
    app = create_app()
    assert PACKAGED_FRONTEND_DIR.is_dir()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://single-origin"
    ) as client:
        root = await client.get("/")
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        assert root.headers["cache-control"] == "no-cache"
        assert '<div id="root"></div>' in root.text

        for path in ("/ops", "/chat/DLV4329101999"):
            spa = await client.get(path)
            assert spa.status_code == 200
            assert spa.headers["content-type"].startswith("text/html")
            assert spa.text == root.text

        asset_match = re.search(r'src="(/assets/index-[^"]+\.js)"', root.text)
        assert asset_match is not None
        asset = await client.get(asset_match.group(1))
        assert asset.status_code == 200
        assert "javascript" in asset.headers["content-type"]
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"

        css_match = re.search(r'href="(/assets/index-[^"]+\.css)"', root.text)
        assert css_match is not None
        css = await client.get(css_match.group(1))
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")

        missing_asset = await client.get("/assets/does-not-exist.js")
        assert missing_asset.status_code == 404

        # Existing API, webhook and docs routes keep priority over SPA fallback.
        assert (await client.get("/health")).json()["status"] == "ok"
        assert (await client.get("/openapi.json")).status_code == 200
        assert (await client.get("/docs")).status_code == 200
        unknown_api = await client.get("/api/not-a-real-route")
        assert unknown_api.status_code == 404
        assert unknown_api.json() == {"detail": "Not Found"}
        unknown_webhook = await client.get("/webhooks/not-a-real-route")
        assert unknown_webhook.status_code == 404


def test_resolve_frontend_dir_requires_index_and_supports_override(tmp_path):
    assert resolve_frontend_dir(str(tmp_path / "missing")) is None
    assert resolve_frontend_dir(str(tmp_path)) is None
    (tmp_path / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    assert resolve_frontend_dir(str(tmp_path)) == tmp_path.resolve()
