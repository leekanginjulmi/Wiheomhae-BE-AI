import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

PAGES = ["travel.html", "admin.html", "board.html", "lab.html"]


@pytest.fixture
def web_dir(tmp_path):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    for name in PAGES:
        (root / name).write_text(f"<html>{name}</html>", encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("TOP-SECRET")
    return root


def make_client(monkeypatch, web_dir):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "t")
    monkeypatch.setenv("RIPEYE_WEB_DIR", str(web_dir))
    get_settings.cache_clear()
    return TestClient(app)


@pytest.fixture
def client(monkeypatch, web_dir):
    with make_client(monkeypatch, web_dir) as c:
        yield c
    get_settings.cache_clear()


@pytest.mark.parametrize("name", PAGES)
def test_pages_served(client, name):
    res = client.get(f"/demo/{name}?zone=A")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert name in res.text


def test_static_asset_and_head(client):
    res = client.get("/demo/assets/app.js")
    assert res.status_code == 200 and "javascript" in res.headers["content-type"]
    assert client.head("/demo/travel.html").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "%2e%2e/secret.txt",
        "%2e%2e%2fsecret.txt",
        "%252e%252e/secret.txt",
        "assets/../../secret.txt",
        "/etc/passwd",
        "assets",
        "nope.html",
        "a%00b.html",
    ],
)
def test_traversal_and_missing_are_404(client, path):
    res = client.get(f"/demo/{path}")
    assert res.status_code == 404
    assert "TOP-SECRET" not in res.text
    assert res.json()["error"] == "NOT_FOUND"


def test_api_still_wins_over_static(client):
    assert client.get("/demo/health").json() == {"status": "ok"}
    assert client.get("/demo/api/public/zones/A").json()["zoneId"] == "A"
    assert client.get("/demo/api/admin/scene").status_code == 401


def test_missing_web_dir_disables_static_only(monkeypatch, tmp_path):
    with make_client(monkeypatch, tmp_path / "does-not-exist") as c:
        assert c.get("/demo/health").status_code == 200
        assert c.get("/demo/api/public/zones/A").status_code == 200
        assert c.get("/demo/travel.html").status_code == 404
    get_settings.cache_clear()
