import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.delenv("RIPEYE_BUNDLE_PATH", raising=False)
    get_settings.cache_clear()
    with TestClient(app) as c:  # lifespan → 매 테스트 새 상태
        yield c
    get_settings.cache_clear()


def closure(client, zone, action, version, headers=AUTH):
    return client.post(
        f"/demo/api/admin/zones/{zone}/closure",
        json={"action": action, "expectedVersion": version},
        headers=headers,
    )


def test_health(client):
    body = client.get("/demo/health").json()
    assert body["status"] == "ok"
    assert set(body) == {"status", "instanceId", "startedAt"}


def test_public_initial_state(client):
    res = client.get("/demo/api/public/zones/A")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["demo"] is True and body["zoneId"] == "A"
    assert body["closure"] == {
        "status": "UNCONFIRMED",
        "version": 0,
        "confirmedAt": None,
        "message": None,
    }
    assert body["observation"]["source"] == "UNAVAILABLE"
    assert "assessment" not in str(body) and "bbox" not in str(body)


def test_unknown_zone_404(client):
    res = client.get("/demo/api/public/zones/C")
    assert res.status_code == 404
    assert res.json()["error"] == "ZONE_NOT_FOUND"


def test_admin_requires_token(client):
    assert client.get("/demo/api/admin/scene").status_code == 401
    assert (
        client.get("/demo/api/admin/scene", headers={"Authorization": "Bearer x"}).status_code
        == 401
    )
    assert client.get("/demo/api/admin/media/s01.png").status_code == 401
    # 인증이 본문 검증보다 먼저: 잘못된 본문이어도 401
    res = client.post("/demo/api/admin/zones/A/closure", json={"nope": 1})
    assert res.status_code == 401


def test_admin_locked_when_token_unset(monkeypatch):
    monkeypatch.delenv("RIPEYE_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "")
    get_settings.cache_clear()
    with TestClient(app) as c:
        assert (
            c.get("/demo/api/admin/scene", headers={"Authorization": "Bearer "}).status_code == 401
        )
    get_settings.cache_clear()


def test_scene_flow(client):
    assert client.get("/demo/api/admin/scene", headers=AUTH).json() == {"scene": None}
    res = client.post("/demo/api/admin/scene", json={"sceneId": "S02"}, headers=AUTH)
    assert res.status_code == 200
    assert res.json()["scene"]["assessment"] == "REVIEW_FIRST"
    assert client.get("/demo/api/admin/scene", headers=AUTH).json()["scene"]["sceneId"] == "S02"
    assert (
        client.post("/demo/api/admin/scene", json={"sceneId": "S99"}, headers=AUTH).status_code
        == 404
    )
    assert client.post("/demo/api/admin/scene", json={}, headers=AUTH).status_code == 422


def test_media(client):
    res = client.get("/demo/api/admin/media/s01.png", headers=AUTH)
    assert res.status_code == 200 and res.headers["content-type"] == "image/png"
    for bad in ["nope.png", "..%2Fbundle.v1.json", "%2Fetc%2Fpasswd", "..", "assets"]:
        assert client.get(f"/demo/api/admin/media/{bad}", headers=AUTH).status_code == 404


def test_closure_sequence(client):
    # 장면 선택은 통제에 영향 없음
    client.post("/demo/api/admin/scene", json={"sceneId": "S02"}, headers=AUTH)
    assert client.get("/demo/api/public/zones/A").json()["closure"]["status"] == "UNCONFIRMED"

    res = closure(client, "A", "PUBLISH", 0)
    assert res.status_code == 200
    c = res.json()["closure"]
    assert (c["status"], c["version"], c["message"]) == ("CLOSED", 1, "A구역 입수 통제 중")
    assert c["confirmedAt"].endswith("Z")
    assert res.headers["cache-control"] == "no-store"
    # B는 영향 없음
    assert client.get("/demo/api/public/zones/B").json()["closure"]["status"] == "UNCONFIRMED"

    # 이전 버전 → 409, 상태 유지
    res = closure(client, "A", "LIFT", 0)
    assert res.status_code == 409
    assert res.json() == {
        "error": "VERSION_CONFLICT",
        "detail": "expectedVersion 0 != current 1",
        "currentVersion": 1,
        "currentStatus": "CLOSED",
    }
    # 토큰 없음 → 401
    assert closure(client, "A", "LIFT", 1, headers={}).status_code == 401
    # S04 선택해도 통제 유지
    client.post("/demo/api/admin/scene", json={"sceneId": "S04"}, headers=AUTH)
    assert client.get("/demo/api/public/zones/A").json()["closure"]["status"] == "CLOSED"

    res = closure(client, "A", "LIFT", 1)
    c = res.json()["closure"]
    assert (c["status"], c["version"], c["message"]) == ("LIFTED", 2, "A구역 통제 해제")
    # 해제 후 재게시 가능
    assert closure(client, "A", "PUBLISH", 2).json()["closure"]["version"] == 3


def test_invalid_transitions_and_input(client):
    assert closure(client, "A", "LIFT", 0).status_code == 409  # UNCONFIRMED에서 해제 불가
    closure(client, "A", "PUBLISH", 0)
    res = closure(client, "A", "PUBLISH", 1)  # CLOSED에서 재게시 불가
    assert res.status_code == 409 and res.json()["currentStatus"] == "CLOSED"
    assert closure(client, "C", "PUBLISH", 0).status_code == 404
    assert closure(client, "A", "BOGUS", 1).status_code == 422
    assert closure(client, "A", "PUBLISH", -1).status_code == 422


def test_invalid_bundle_falls_back_to_fixture(monkeypatch, tmp_path):
    (tmp_path / "bundle.v1.json").write_text('{"schemaVersion": 1, "scenes": [{"sceneId": "X"}]}')
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(tmp_path / "bundle.v1.json"))
    get_settings.cache_clear()
    with TestClient(app) as c:
        res = c.post("/demo/api/admin/scene", json={"sceneId": "S01"}, headers=AUTH)
        assert res.status_code == 200
    get_settings.cache_clear()


@pytest.mark.parametrize("version", [True, 0.0, "0", None, 1.5])
def test_expected_version_must_be_integer(client, version):
    res = closure(client, "A", "PUBLISH", version)
    assert res.status_code == 422
    # 상태는 바뀌지 않는다
    assert client.get("/demo/api/public/zones/A").json()["closure"]["version"] == 0


def test_error_responses_are_not_cached(client):
    assert (
        client.post("/demo/api/admin/zones/A/closure", json={}, headers=AUTH).headers[
            "cache-control"
        ]
        == "no-store"
    )  # 422
    res = client.post("/demo/api/public/zones/A")  # 405
    assert res.headers["cache-control"] == "no-store"
    assert "GET" in res.headers["allow"]
    assert client.get("/demo/api/public/zones/Z").headers["cache-control"] == "no-store"  # 404


def test_head_is_supported(client):
    assert client.head("/demo/health").status_code == 200
    res = client.head("/demo/api/public/zones/A")
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"


def test_concurrent_publish_has_single_winner(client):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=16) as pool:
        codes = list(pool.map(lambda _: closure(client, "B", "PUBLISH", 0).status_code, range(64)))
    assert codes.count(200) == 1 and codes.count(409) == 63
    assert client.get("/demo/api/public/zones/B").json()["closure"]["version"] == 1


def test_warns_when_more_than_one_worker(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    get_settings.cache_clear()
    with caplog.at_level(logging.WARNING, logger="ripeye"), TestClient(app):
        pass
    get_settings.cache_clear()
    assert "WEB_CONCURRENCY=4" in caplog.text


def test_no_worker_warning_by_default(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    get_settings.cache_clear()
    with caplog.at_level(logging.WARNING, logger="ripeye"), TestClient(app):
        pass
    get_settings.cache_clear()
    assert "WEB_CONCURRENCY" not in caplog.text
