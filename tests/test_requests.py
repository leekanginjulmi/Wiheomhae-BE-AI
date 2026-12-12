import json
import shutil
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE
from app.ripeye.requests import MAX_REQUESTS

TOKEN = "req-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RIP = [0.41, 0.31, 0.66, 0.68]
INSIDE = [0.49, 0.42, 0.54, 0.51]


def scene(sid, zone, assessment, dwell=None, in_water=True):
    return {
        "sceneId": sid,
        "cameraId": "CAM1",
        "zoneId": zone,
        "capturedAt": None,
        "mediaPath": "s01.png",
        "inputMode": "SIMULATED",
        "assessment": assessment,
        "rip": {"source": "SIMULATED", "detections": [{"bbox": RIP, "score": None}]},
        "people": {
            "source": "SIMULATED",
            "detections": [
                {"bbox": INSIDE, "score": None, "inWater": in_water, "dwellSeconds": dwell}
            ],
        },
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE_BUNDLE.parent, tmp_path / "b")
    path = tmp_path / "b" / "bundle.v1.json"
    scenes = [
        scene("S21", "4", "REVIEW_FIRST", dwell=5.0),
        scene("S22", "6", "REVIEW_FIRST", dwell=2.0),
        scene("S23", "8", "REVIEW_FIRST"),
        scene("S24", "9", "RIP_SUSPECTED", in_water=False),
    ]
    path.write_text(json.dumps({"schemaVersion": 1, "scenes": scenes}), encoding="utf-8")
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(path))
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def create(client, zone="5", kind="person_in_rip"):
    return client.post(
        "/demo/api/admin/requests", json={"zoneId": zone, "kind": kind}, headers=AUTH
    )


def dispatch(client, rid, version):
    return client.post(
        f"/demo/api/admin/requests/{rid}/dispatch", json={"expectedVersion": version}, headers=AUTH
    )


def select(client, sid):
    return client.post("/demo/api/admin/scene", json={"sceneId": sid}, headers=AUTH)


def test_create_and_dispatch_flow(client):
    res = create(client)
    assert res.status_code == 201 and res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["requestId"] == "R-0001" and body["status"] == "open" and body["version"] == 0
    assert [e["to"] for e in body["events"]] == ["open"]
    d = dispatch(client, "R-0001", 0).json()
    assert (d["status"], d["stage"], d["version"]) == ("dispatched", 1, 1)
    assert d["dispatchedAt"] and [e["to"] for e in d["events"]] == ["open", "dispatched"]


def book(client):
    return client.app.state.ripeye.requests


def test_full_lifecycle_versions_and_event_count(client):
    create(client)
    dispatch(client, "R-0001", 0)
    rb = book(client)
    acked = rb.transition("R-0001", "ack", 1, "Z05-L")
    assert (acked["status"], acked["version"], acked["ackedBy"]) == ("acked", 2, "Z05-L")
    done = rb.transition("R-0001", "release", 2, "Z05-L")
    assert (done["status"], done["version"]) == ("released", 3)
    assert len(done["events"]) == 4 and done["releasedAt"]
    assert [e["from"] for e in done["events"]] == [None, "open", "dispatched", "acked"]


@pytest.mark.parametrize(
    ("setup", "action"),
    [("open", "ack"), ("open", "release"), ("dispatched", "release"), ("released", "dispatch")],
)
def test_illegal_transitions_are_409_and_leave_state_unchanged(client, setup, action):
    create(client)
    rb = book(client)
    if setup in ("dispatched", "released"):
        rb.transition("R-0001", "dispatch", 0, "admin")
    if setup == "released":
        rb.transition("R-0001", "ack", 1, "x")
        rb.transition("R-0001", "release", 2, "x")
    before = rb.get("R-0001")
    from app.ripeye.errors import ApiError

    with pytest.raises(ApiError) as e:
        rb.transition("R-0001", action, None, "x")
    assert e.value.status_code == 409 and e.value.extra["currentStatus"] == before["status"]
    assert rb.get("R-0001") == before


def test_version_mismatch_returns_current_version_and_status(client):
    create(client)
    res = dispatch(client, "R-0001", 7)
    assert res.status_code == 409
    body = res.json()
    assert body["error"] == "VERSION_CONFLICT"
    assert (body["currentVersion"], body["currentStatus"]) == (0, "open")


def test_duplicate_create_then_recreate_after_release(client):
    create(client)
    dup = create(client)
    assert dup.status_code == 409 and dup.json()["error"] == "DUPLICATE_REQUEST"
    assert dup.json()["existingRequestId"] == "R-0001"
    create(client, kind="person_swept")  # 종류가 다르면 별개
    rb = book(client)
    rb.transition("R-0001", "dispatch", 0, "a")
    rb.transition("R-0001", "ack", 1, "a")
    rb.transition("R-0001", "release", 2, "a")
    assert create(client).status_code == 201


def test_auto_create_on_review_first_scene(client):
    for _ in range(2):
        assert (
            client.post("/demo/api/admin/scene", json={"sceneId": "S21"}, headers=AUTH).status_code
            == 200
        )
    reqs = client.get("/demo/api/admin/requests", headers=AUTH).json()["requests"]
    assert len(reqs) == 1 and reqs[0]["zoneId"] == "4"
    assert reqs[0]["events"][0]["actor"] == "system"


def test_auto_create_dwell_rules(client):
    select(client, "S22")  # dwell 2초
    assert client.get("/demo/api/admin/requests", headers=AUTH).json()["requests"] == []
    select(client, "S23")  # dwell 미상: 체류 미확인이므로 만들지 않는다
    assert client.get("/demo/api/admin/requests", headers=AUTH).json()["requests"] == []
    select(client, "S21")  # dwell 5초
    assert len(client.get("/demo/api/admin/requests", headers=AUTH).json()["requests"]) == 1
    select(client, "S24")  # REVIEW_FIRST 아님
    assert len(client.get("/demo/api/admin/requests", headers=AUTH).json()["requests"]) == 1


def test_closure_untouched_by_request_lifecycle(client):
    rb = book(client)
    create(client, zone="5")
    rb.transition("R-0001", "dispatch", 0, "a")
    rb.transition("R-0001", "ack", 1, "a")
    rb.transition("R-0001", "release", 2, "a")
    closure = client.get("/demo/api/public/zones/5").json()["closure"]
    assert closure == {"status": "UNCONFIRMED", "version": 0, "confirmedAt": None, "message": None}


def test_snapshot_links_request_summary(client):
    create(client, zone="5")
    dispatch(client, "R-0001", 0)
    by = {z["zoneId"]: z for z in client.get("/demo/api/admin/zones", headers=AUTH).json()["zones"]}
    assert by["5"]["request"] == {
        "requestId": "R-0001", "status": "dispatched", "stage": 1, "version": 1,
    }  # fmt: skip
    assert by["6"]["request"] is None


def test_concurrent_dispatch_has_one_winner(client):
    create(client)
    with ThreadPoolExecutor(64) as pool:
        codes = list(pool.map(lambda _: dispatch(client, "R-0001", 0).status_code, range(64)))
    assert sorted(codes) == [200] + [409] * 63


def test_request_cap_evicts_released_only(client):
    rb = book(client)
    for i in range(600):
        zone = str(i % 15 + 1)
        r = rb.create(zone, "person_in_rip", "t")
        rid = r["requestId"]
        rb.transition(rid, "dispatch", None, "t")
        rb.transition(rid, "ack", None, "t")
        rb.transition(rid, "release", None, "t")
    assert len(rb.all()) <= MAX_REQUESTS == 500
    # 미해제는 제거되지 않는다
    for z in ("1", "2", "3"):
        rb.create(z, "person_swept", "t")
    assert sum(1 for r in rb.all() if r["status"] == "open") == 3


def test_auth_order_and_errors(client):
    assert (
        client.post("/demo/api/admin/requests", json={}).status_code == 401
    )  # 인증이 422보다 먼저
    assert client.get("/demo/api/admin/requests").status_code == 401
    assert (
        client.post("/demo/api/admin/requests", json={"zoneId": "5"}, headers=AUTH).status_code
        == 422
    )
    assert create(client, zone="16").status_code == 404
    assert client.get("/demo/api/admin/requests/R-9999", headers=AUTH).status_code == 404
    assert (
        client.post(
            "/demo/api/admin/requests/R-9999/dispatch", json={"expectedVersion": 0}
        ).status_code
        == 401
    )
    assert dispatch(client, "R-9999", 0).status_code == 404
    assert client.post(
        "/demo/api/admin/requests/R-0001/dispatch", json={"expectedVersion": True}, headers=AUTH
    ).status_code in (404, 422)


def test_list_filter_and_no_safety_wording(client):
    create(client, zone="5")
    create(client, zone="6")
    res = client.get("/demo/api/admin/requests?zoneId=6", headers=AUTH)
    assert [r["zoneId"] for r in res.json()["requests"]] == ["6"]
    for banned in ("안전", "이상 없음", "SAFE"):
        assert banned not in client.get("/demo/api/admin/requests", headers=AUTH).text
