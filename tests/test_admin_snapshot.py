import json
import shutil
import statistics
import time

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE

TOKEN = "snap-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RIP = [0.41, 0.31, 0.66, 0.68]


def scene(sid, zone, assessment, people, rip=(RIP,), captured="2026-12-12T05:30:00Z"):
    return {
        "sceneId": sid,
        "cameraId": "CAM1",
        "zoneId": zone,
        "capturedAt": captured,
        "mediaPath": "s01.png",
        "inputMode": "SIMULATED",
        "assessment": assessment,
        "rip": {
            "source": "SIMULATED",
            "detections": [{"bbox": list(b), "score": None} for b in rip],
        },
        "people": {
            "source": "SIMULATED",
            "detections": [{"bbox": b, "score": None, "inWater": w} for b, w in people],
        },
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE_BUNDLE.parent, tmp_path / "b")
    path = tmp_path / "b" / "bundle.v1.json"
    inside = [0.49, 0.42, 0.54, 0.51]
    outside = [0.05, 0.8, 0.1, 0.9]
    data = {
        "schemaVersion": 1,
        "scenes": [
            scene("S11", "4", "REVIEW_FIRST", [(inside, True), (outside, False)]),
            scene("S12", "9", "RIP_SUSPECTED", [(outside, False)]),
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(path))
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def select(client, sid):
    res = client.post("/demo/api/admin/scene", json={"sceneId": sid}, headers=AUTH)
    assert res.status_code == 200
    return res


def test_snapshot_lists_15_zones_in_order(client):
    res = client.get("/demo/api/admin/zones", headers=AUTH)
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    body = res.json()
    assert [z["zoneId"] for z in body["zones"]] == [str(i) for i in range(1, 16)]
    assert body["serverNow"].endswith("Z") and len(body["instanceId"]) == 32
    assert body["dataAt"] is None and body["inputMode"] == "전체 모의"


def test_before_scene_selection_no_assessment_anywhere(client):
    zones = client.get("/demo/api/admin/zones", headers=AUTH).json()["zones"]
    assert all(z["assessment"] is None and z["analysis"] is None for z in zones)
    assert all(z["request"] is None for z in zones)


def test_selected_scene_fills_only_its_zone(client):
    select(client, "S11")
    body = client.get("/demo/api/admin/zones", headers=AUTH).json()
    by = {z["zoneId"]: z for z in body["zones"]}
    assert by["4"]["assessment"] == "REVIEW_FIRST"
    assert by["4"]["analysis"] == {
        "ripSource": "SIMULATED",
        "peopleSource": "SIMULATED",
        "ripBoxes": 1,
        "people": 2,
        "peopleInRip": 1,
    }
    assert [z for z, v in by.items() if v["assessment"] is not None] == ["4"]
    assert body["dataAt"] == "2026-12-12T05:30:00Z"


def test_closure_shows_in_snapshot(client):
    res = client.post(
        "/demo/api/admin/zones/3/closure",
        json={"action": "PUBLISH", "expectedVersion": 0},
        headers=AUTH,
    )
    assert res.status_code == 200
    by = {z["zoneId"]: z for z in client.get("/demo/api/admin/zones", headers=AUTH).json()["zones"]}
    assert (by["3"]["closure"]["status"], by["3"]["closure"]["version"]) == ("CLOSED", 1)
    others = [z for k, z in by.items() if k != "3"]
    assert len(others) == 14
    assert all(
        (z["closure"]["status"], z["closure"]["version"]) == ("UNCONFIRMED", 0) for z in others
    )
    assert all(set(z["observation"]) >= {"source", "ripIndex"} for z in others)


def test_detail_includes_scene_and_meta(client):
    select(client, "S12")
    res = client.get("/demo/api/admin/zones/9", headers=AUTH)
    body = res.json()
    assert body["zoneId"] == "9" and body["assessment"] == "RIP_SUSPECTED"
    assert body["scene"]["sceneId"] == "S12" and body["scene"]["mediaPath"] == "s01.png"
    assert body["instanceId"] and body["serverNow"]
    other = client.get("/demo/api/admin/zones/8", headers=AUTH).json()
    assert other["scene"] is None and other["assessment"] is None


def test_detail_accepts_legacy_zone_without_listing_it(client):
    assert client.get("/demo/api/admin/zones/A", headers=AUTH).status_code == 200
    zones = client.get("/demo/api/admin/zones", headers=AUTH).json()["zones"]
    assert "A" not in [z["zoneId"] for z in zones]


def test_auth_and_not_found(client):
    assert client.get("/demo/api/admin/zones").status_code == 401
    assert client.get("/demo/api/admin/zones/4").status_code == 401
    assert (
        client.get("/demo/api/admin/zones", headers={"Authorization": "Bearer x"}).status_code
        == 401
    )
    assert client.get("/demo/api/admin/zones/16", headers=AUTH).status_code == 404
    # 인증이 404보다 먼저
    assert client.get("/demo/api/admin/zones/16").status_code == 401


def test_no_safety_wording(client):
    select(client, "S11")
    text = client.get("/demo/api/admin/zones", headers=AUTH).text
    detail = client.get("/demo/api/admin/zones/4", headers=AUTH).text
    for banned in ("안전", "이상 없음", "이상없음", "SAFE", "ALL_CLEAR"):
        assert banned not in text and banned not in detail


def test_snapshot_latency_1000_calls(client):
    select(client, "S11")
    samples = []
    for _ in range(1000):
        t = time.perf_counter()
        client.get("/demo/api/admin/zones", headers=AUTH)
        samples.append((time.perf_counter() - t) * 1000)
    samples.sort()
    mean, median, p95 = statistics.mean(samples), statistics.median(samples), samples[949]
    print(f"snapshot 1000 calls: mean={mean:.2f}ms median={median:.2f}ms p95={p95:.2f}ms")
    # 테스트 클라이언트(프로세스 내부) 기준. 공유 CI 러너의 일시적 지연에 평균이 흔들리므로
    # 중앙값으로 판정한다. 실서버 수치는 PR에 별도 기록한다.
    assert median < 5 and p95 < 20
