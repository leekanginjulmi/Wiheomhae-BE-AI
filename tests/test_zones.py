import json
import shutil
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE, validate_file
from app.ripeye.state import ZONES, RipeyeState

TOKEN = "zone-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ALL = ["A", "B", *[str(i) for i in range(1, 16)]]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def closure(client, zone, action, version):
    return client.post(
        f"/demo/api/admin/zones/{zone}/closure",
        json={"action": action, "expectedVersion": version},
        headers=AUTH,
    )


def test_zone_set_is_exactly_17():
    assert list(ZONES) == ALL


@pytest.mark.parametrize("zone", ALL)
def test_every_valid_zone_is_readable(client, zone):
    res = client.get(f"/demo/api/public/zones/{zone}")
    assert res.status_code == 200
    body = res.json()
    assert body["zoneId"] == zone
    assert body["closure"] == {
        "status": "UNCONFIRMED",
        "version": 0,
        "confirmedAt": None,
        "message": None,
    }


@pytest.mark.parametrize("zone", ["0", "16", "a", "01", "C", "-1", "1.0", " 1"])
def test_invalid_zones_are_404(client, zone):
    assert client.get(f"/demo/api/public/zones/{zone}").status_code == 404
    assert closure(client, zone, "PUBLISH", 0).status_code == 404


def test_zones_are_independent(client):
    assert closure(client, "5", "PUBLISH", 0).status_code == 200
    for other in ALL:
        body = client.get(f"/demo/api/public/zones/{other}").json()["closure"]
        expected = ("CLOSED", 1) if other == "5" else ("UNCONFIRMED", 0)
        assert (body["status"], body["version"]) == expected, other


def test_zone_15_publish_then_lift(client):
    r1 = closure(client, "15", "PUBLISH", 0).json()["closure"]
    r2 = closure(client, "15", "LIFT", 1).json()["closure"]
    assert (r1["status"], r1["version"], r1["message"]) == ("CLOSED", 1, "15구역 입수 통제 중")
    assert (r2["status"], r2["version"], r2["message"]) == ("LIFTED", 2, "15구역 통제 해제")


def test_health_has_instance_fields(client):
    a = client.get("/demo/health").json()
    b = client.get("/demo/health").json()
    assert a["status"] == "ok" and a["instanceId"] == b["instanceId"]
    assert a["startedAt"].endswith("Z") and len(a["instanceId"]) == 32
    with TestClient(app) as other:  # 앱 재생성 = 재시작
        assert other.get("/demo/health").json()["instanceId"] != a["instanceId"]


def test_clock_is_injectable():
    fixed = datetime(2026, 12, 12, 5, 32, 0, tzinfo=UTC)
    state = RipeyeState(None, clock=lambda: fixed)
    assert state.started_at == "2026-12-12T05:32:00Z"
    out = state.apply_closure("7", "PUBLISH", 0)
    assert out["closure"]["confirmedAt"] == "2026-12-12T05:32:00Z"


def test_bundle_accepts_numbered_zone_and_rejects_16(tmp_path):
    def build(zone):
        d = tmp_path / zone
        shutil.copytree(FIXTURE_BUNDLE.parent, d)
        path = d / "bundle.v1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["scenes"][0]["zoneId"] = zone
        data["playbacks"] = []  # 이 테스트는 구역 번호 검증만 본다
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    loaded, errors = validate_file(build("7"))
    assert errors == [] and loaded.scenes["S01"].zoneId == "7"
    loaded, errors = validate_file(build("16"))
    assert loaded is None and any("zoneId" in e for e in errors)
