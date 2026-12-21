"""Tests verifying the static HTML/CSS/JS web UI is served cleanly by FastAPI."""

from pathlib import Path

from fastapi.testclient import TestClient

from reccur.api import create_app

WEB_DIR = Path(__file__).resolve().parent.parent / "src" / "reccur" / "web"


def test_root_redirects_and_serves_static_web_ui() -> None:
    app = create_app()
    with TestClient(app) as client:
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"] == "/ui/"

        html = client.get("/ui/")
        assert html.status_code == 200
        assert "text/html" in html.headers["content-type"]
        assert "Reccur" in html.text
        assert "/ui/styles.css" in html.text
        assert "/ui/app.js" in html.text

        css = client.get("/ui/styles.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]

        js = client.get("/ui/app.js")
        assert js.status_code == 200
        assert "javascript" in js.headers["content-type"]


def test_web_js_avoids_unsafe_inner_html() -> None:
    js_text = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js_text
    assert "outerHTML" not in js_text
    assert "document.write" not in js_text
