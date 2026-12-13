import json

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE
from app.ripeye.state import RipeyeState

ADMIN = {"Authorization": "Bearer admin-tok"}
RESP = {"Authorization": "Bearer resp-tok", "X-Responder-Id": "Z05-L"}
URL = "/demo/api/admin/scenes"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "resp-tok")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def test_lists_every_bundle_scene_in_bundle_order(client):
    expected = [s["sceneId"] for s in json.loads(FIXTURE_BUNDLE.read_text("utf-8"))["scenes"]]
    res = client.get(URL, headers=ADMIN)
    assert res.status_code == 200
    scenes = res.json()["scenes"]
    assert [s["sceneId"] for s in scenes] == expected
    assert len(scenes) == 4


def test_item_has_summary_fields_only(client):
    item = client.get(URL, headers=ADMIN).json()["scenes"][0]
    assert set(item) == {
        "sceneId",
        "zoneId",
        "capturedAt",
        "mediaPath",
        "inputMode",
        "assessment",
    }
    assert item["mediaPath"].endswith(".png")


def test_listing_does_not_change_selected_scene(client):
    client.get(URL, headers=ADMIN)
    assert client.get("/demo/api/admin/scene", headers=ADMIN).json() == {"scene": None}


def test_requires_admin_token(client):
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=RESP).status_code == 401  # 담당자 토큰으로는 불가


def test_no_bundle_returns_empty_list():
    assert RipeyeState(None).scene_list() == []
