from __future__ import annotations

import re

from fastapi.testclient import TestClient


def test_frontend_root_and_assets_served(app):
    client = TestClient(app)
    try:
        root = client.get("/")
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        html = root.text
        assert "Quality Desk" in html
        assert "login-form" in html
        assert "/static/styles.css" in html
        assert "/static/app.js" in html

        css = client.get("/static/styles.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        assert "--brand" in css.text

        js = client.get("/static/app.js")
        assert js.status_code == 200
        assert "javascript" in js.headers["content-type"]
        assert "handleLoginSubmit" in js.text

        # Every locally referenced static asset is reachable.
        for asset in set(re.findall(r"/static/[A-Za-z0-9._-]+", html)):
            response = client.get(asset)
            assert response.status_code == 200, asset
    finally:
        client.close()


def test_frontend_assets_do_not_require_auth(deepa):
    # Static page must load before login; API remains protected.
    assert deepa.get("/").status_code == 200
    assert deepa.get("/static/app.js").status_code == 200


def test_api_still_protected_alongside_frontend(make_client):
    client = make_client()
    assert client.get("/lots").status_code == 401
    assert client.get("/").status_code == 200
