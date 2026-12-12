import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.roster import FIXTURE_ROSTER

ADMIN = {"Authorization": "Bearer admin-tok"}
RESP = {"Authorization": "Bearer resp-tok", "X-Responder-Id": "Z05-L"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "resp-tok")
    monkeypatch.delenv("RIPEYE_ROSTER_PATH", raising=False)
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def duty(client, rid, value, headers=ADMIN):
    return client.post(
        f"/demo/api/admin/responders/{rid}/duty", json={"onDuty": value}, headers=headers
    )


def dispatch(client, zone="5"):
    body = {"zoneId": zone, "kind": "person_in_rip"}
    rid = client.post("/demo/api/admin/requests", json=body, headers=ADMIN).json()["requestId"]
    res = client.post(
        f"/demo/api/admin/requests/{rid}/dispatch", json={"expectedVersion": 0}, headers=ADMIN
    )
    assert res.status_code == 200
    return res.json()


def stage1(req):
    return [r["responderId"] for r in req["recipients"] if r["stage"] == 1]


def test_list_has_61_and_all_zones_fully_staffed(client):
    body = client.get("/demo/api/admin/responders", headers=ADMIN).json()
    assert len(body["responders"]) == 61
    assert list(body["dutyByZone"]) == [str(i) for i in range(1, 16)]
    assert all(v == {"onDuty": 4, "total": 4} for v in body["dutyByZone"].values())
    assert body["controlCenter"] == {"onDuty": 1, "total": 1}


def test_off_duty_applies_to_next_dispatch_only(client):
    first = dispatch(client, "5")
    assert len(stage1(first)) == 4
    changed = duty(client, "Z05-M3", False)
    assert changed.status_code == 200 and changed.json()["onDuty"] is False
    # 이미 호출된 요청은 소급 변경되지 않는다
    still = client.get(f"/demo/api/admin/requests/{first['requestId']}", headers=ADMIN).json()
    assert len(stage1(still)) == 4
    # 이후 호출부터 반영: 같은 구역 두 번째 요청(종류 다름)
    body = {"zoneId": "5", "kind": "person_swept"}
    rid = client.post("/demo/api/admin/requests", json=body, headers=ADMIN).json()["requestId"]
    second = client.post(
        f"/demo/api/admin/requests/{rid}/dispatch", json={"expectedVersion": 0}, headers=ADMIN
    ).json()
    assert stage1(second) == ["Z05-L", "Z05-M1", "Z05-M2"]
    zone5 = client.get("/demo/api/admin/responders", headers=ADMIN).json()["dutyByZone"]["5"]
    assert zone5 == {"onDuty": 3, "total": 4}


def test_return_to_duty_restores_four(client):
    duty(client, "Z07-M1", False)
    duty(client, "Z07-M1", True)
    assert len(stage1(dispatch(client, "7"))) == 4


def test_same_value_is_idempotent_and_not_logged(client, caplog):
    with caplog.at_level(logging.INFO, logger="ripeye.api"):
        assert duty(client, "Z05-L", True).status_code == 200  # 이미 근무 중
        assert "duty" not in caplog.text
        duty(client, "Z05-L", False)
        duty(client, "Z05-L", False)
    assert caplog.text.count("duty Z05-L") == 1


def test_zone_with_nobody_on_duty_still_dispatches_and_escalates():
    from datetime import UTC, datetime, timedelta

    from app.ripeye.roster import load_roster
    from app.ripeye.state import RipeyeState

    now = [datetime(2026, 12, 12, 5, 0, 0, tzinfo=UTC)]
    state = RipeyeState(None, clock=lambda: now[0], roster=load_roster(None))
    for rid in ("Z05-L", "Z05-M1", "Z05-M2", "Z05-M3"):
        state.roster.set_duty(rid, False)
    created = state.requests.create("5", "person_in_rip", "t")["requestId"]
    plan = [(stage, r.id, r.role) for stage, r in state.roster.plan("5")]
    state.requests.transition(created, "dispatch", None, "admin", recipients=plan)
    assert {stage for stage, _, _ in plan} == {2, 3}  # 구역 근무자 0명
    now[0] += timedelta(seconds=20)
    assert [i["requestId"] for i in state.requests.inbox("Z04-L")] == [created]
    now[0] += timedelta(seconds=20)
    assert state.requests.get(created)["stage"] == 3
    assert state.requests.inbox("CC-1")[0]["recipientState"] == "received"


def test_token_hidden_when_roster_has_tokens(monkeypatch, tmp_path):
    data = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
    data["responders"][0]["token"] = "secret-personal"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "resp-tok")
    monkeypatch.setenv("RIPEYE_ROSTER_PATH", str(path))
    get_settings.cache_clear()
    with TestClient(app) as c:
        listed = c.get("/demo/api/admin/responders", headers=ADMIN)
        changed = duty(c, data["responders"][0]["id"], False)
    get_settings.cache_clear()
    assert "secret-personal" not in listed.text and "secret-personal" not in changed.text
    assert '"token"' not in listed.text and '"token"' not in changed.text


def test_auth_and_validation(client):
    url = "/demo/api/admin/responders"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=RESP).status_code == 401  # 담당자 토큰으로는 불가
    assert client.post(f"{url}/Z05-L/duty", json={"onDuty": False}).status_code == 401
    assert client.post(f"{url}/Z05-L/duty", json={"onDuty": False}, headers=RESP).status_code == 401
    assert duty(client, "NOBODY", True).status_code == 404
    for bad in ("false", 0, 1, None, "yes"):
        res = client.post(f"{url}/Z05-L/duty", json={"onDuty": bad}, headers=ADMIN)
        assert res.status_code == 422, bad
    assert client.post(f"{url}/Z05-L/duty", json={}, headers=ADMIN).status_code == 422
    assert (
        client.post(f"{url}/Z05-L/duty", json={"onDuty": True, "x": 1}, headers=ADMIN).status_code
        == 422
    )
    # 인증이 본문 검증보다 먼저
    assert client.post(f"{url}/Z05-L/duty", json={}).status_code == 401


def test_roster_less_server_is_safe(client):
    client.app.state.ripeye.roster = None
    body = client.get("/demo/api/admin/responders", headers=ADMIN).json()
    assert body["responders"] == [] and body["dutyByZone"] == {}
    assert duty(client, "Z05-L", False).status_code == 404
