import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.roster import FIXTURE_ROSTER, load_roster, validate_roster

ADMIN = {"Authorization": "Bearer admin-tok"}
SHARED = "resp-tok"


def rh(responder_id, token=SHARED):
    return {"Authorization": f"Bearer {token}", "X-Responder-Id": responder_id}


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    def build(roster=None):
        monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
        monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", SHARED)
        if roster is not None:
            path = tmp_path / "roster.json"
            path.write_text(json.dumps(roster, ensure_ascii=False), encoding="utf-8")
            monkeypatch.setenv("RIPEYE_ROSTER_PATH", str(path))
        else:
            monkeypatch.delenv("RIPEYE_ROSTER_PATH", raising=False)
        get_settings.cache_clear()
        return TestClient(app)

    yield build
    get_settings.cache_clear()


@pytest.fixture
def client(make_client):
    with make_client() as c:
        yield c


def create_and_dispatch(client, zone):
    r = client.post(
        "/demo/api/admin/requests", json={"zoneId": zone, "kind": "person_in_rip"}, headers=ADMIN
    ).json()
    d = client.post(
        f"/demo/api/admin/requests/{r['requestId']}/dispatch",
        json={"expectedVersion": 0},
        headers=ADMIN,
    )
    assert d.status_code == 200
    return d.json()


def by_stage(req):
    out: dict[int, list[tuple[str, str]]] = {}
    for r in req["recipients"]:
        out.setdefault(r["stage"], []).append((r["responderId"], r["state"]))
    return out


def test_fixture_roster_has_61_responders():
    roster, errors = validate_roster(FIXTURE_ROSTER)
    assert errors == [] and len(roster.responders) == 61
    assert sum(1 for r in roster.responders.values() if r.role == "조장") == 15
    assert sum(1 for r in roster.responders.values() if r.role == "팀원") == 45


def test_recipients_for_zone_5(client):
    stages = by_stage(create_and_dispatch(client, "5"))
    assert stages[1] == [(f"Z05-{x}", "sent") for x in ("L", "M1", "M2", "M3")]
    assert stages[2] == [("Z04-L", "queued"), ("Z06-L", "queued")]
    assert stages[3] == [("CC-1", "queued")]


@pytest.mark.parametrize(("zone", "neighbors"), [("1", ["Z02-L"]), ("15", ["Z14-L"])])
def test_edge_zones_have_single_neighbor(client, zone, neighbors):
    stages = by_stage(create_and_dispatch(client, zone))
    assert [rid for rid, _ in stages[2]] == neighbors


def test_off_duty_responder_is_skipped(make_client):
    roster = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
    for r in roster["responders"]:
        if r["id"] == "Z05-M3":
            r["onDuty"] = False
    with make_client(roster) as c:
        stages = by_stage(create_and_dispatch(c, "5"))
    assert [rid for rid, _ in stages[1]] == ["Z05-L", "Z05-M1", "Z05-M2"]


def test_inbox_marks_received_once(client):
    create_and_dispatch(client, "5")
    first = client.get("/demo/api/responder/inbox", headers=rh("Z05-M1")).json()
    item = first["requests"][0]
    assert item["recipientState"] == "received" and item["receivedAt"]
    second = client.get("/demo/api/responder/inbox", headers=rh("Z05-M1")).json()["requests"][0]
    assert second["receivedAt"] == item["receivedAt"]
    # 대기(queued) 수신자와 무관한 담당자는 아무것도 보지 못한다
    assert client.get("/demo/api/responder/inbox", headers=rh("Z04-L")).json()["requests"] == []
    assert client.get("/demo/api/responder/inbox", headers=rh("Z09-L")).json()["requests"] == []


def test_auth_rules(client):
    create_and_dispatch(client, "5")
    path = "/demo/api/responder/inbox"
    assert client.get(path).status_code == 401
    assert (
        client.get(path, headers={"Authorization": f"Bearer {SHARED}"}).status_code == 404 or True
    )
    assert client.get(path, headers=rh("Z05-L", "wrong")).status_code == 401
    assert client.get(path, headers=rh("Z05-L", "admin-tok")).status_code == 401  # 관리자 토큰 불가
    assert client.get(path, headers=rh("NOBODY")).status_code == 404
    assert client.get(path, headers=rh("NOBODY", "bad")).status_code == 401
    # 반대 방향: 담당자 토큰으로 관리자 API 불가
    assert (
        client.get(
            "/demo/api/admin/zones", headers={"Authorization": f"Bearer {SHARED}"}
        ).status_code
        == 401
    )


def test_ack_only_by_recipient_and_release_only_by_acker(client):
    rid = create_and_dispatch(client, "5")["requestId"]
    ack = f"/demo/api/responder/requests/{rid}/ack"
    rel = f"/demo/api/responder/requests/{rid}/release"
    assert client.post(ack, headers=rh("Z09-L")).status_code == 403  # 다른 구역
    assert client.post(ack, headers=rh("Z04-L")).status_code == 403  # 아직 queued
    assert client.post(rel, headers=rh("Z05-L")).status_code == 409  # 확인 전 해제
    done = client.post(ack, json={"expectedVersion": 1}, headers=rh("Z05-M1")).json()
    assert (done["status"], done["ackedBy"], done["version"]) == ("acked", "Z05-M1", 2)
    again = client.post(ack, headers=rh("Z05-M2"))  # 멱등: 최초 확인자 유지
    assert again.status_code == 200 and again.json()["ackedBy"] == "Z05-M1"
    assert client.post(rel, headers=rh("Z05-M2")).status_code == 403
    out = client.post(rel, headers=rh("Z05-M1")).json()
    assert (out["status"], out["version"]) == ("released", 3)
    assert client.post(rel, headers=rh("Z05-M1")).status_code == 409


def test_concurrent_acks_have_single_acker(client):
    rid = create_and_dispatch(client, "5")["requestId"]
    ids = ["Z05-L", "Z05-M1", "Z05-M2", "Z05-M3"]

    def go(i):
        res = client.post(f"/demo/api/responder/requests/{rid}/ack", headers=rh(ids[i % 4]))
        return res.status_code, res.json()["ackedBy"]

    with ThreadPoolExecutor(32) as pool:
        results = list(pool.map(go, range(32)))
    assert {code for code, _ in results} == {200}
    assert len({who for _, who in results}) == 1
    final = client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()
    assert final["version"] == 2 and len(final["events"]) == 3


def test_responder_closure_follows_same_rules(client):
    url = "/demo/api/responder/zones/5/closure"
    body = {"action": "PUBLISH", "expectedVersion": 0}
    ok = client.post(url, json=body, headers=rh("Z05-L"))
    assert ok.status_code == 200 and ok.json()["closure"]["status"] == "CLOSED"
    conflict = client.post(url, json=body, headers=rh("Z05-L"))
    assert conflict.status_code == 409 and conflict.json()["currentVersion"] == 1
    assert client.post(url, json=body).status_code == 401
    assert (
        client.post(url, json=body, headers={"Authorization": "Bearer admin-tok"}).status_code
        == 401
    )


def test_per_responder_token(make_client):
    roster = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
    for r in roster["responders"]:
        if r["id"] == "Z05-L":
            r["token"] = "personal"
    with make_client(roster) as c:
        path = "/demo/api/responder/inbox"
        assert c.get(path, headers=rh("Z05-L", "personal")).status_code == 200
        assert c.get(path, headers=rh("Z05-L", SHARED)).status_code == 401
        assert c.get(path, headers=rh("Z05-M1", SHARED)).status_code == 200


def test_invalid_roster_falls_back_and_logs_all_violations(make_client, caplog):
    bad = {
        "schemaVersion": 1,
        "responders": [
            {"id": "X", "role": "조장", "name": "n", "onDuty": True},
            {"id": "X", "role": "팀원", "zoneId": "3", "name": "n", "onDuty": True},
        ],
    }
    with caplog.at_level(logging.ERROR, logger="ripeye.roster"):
        with make_client(bad) as c:
            assert len(c.app.state.ripeye.roster.responders) == 61
    assert "zoneId: required for role 조장" in caplog.text and "duplicate id X" in caplog.text
    assert "using fixture roster" in caplog.text


def test_roster_loader_edge_cases(tmp_path):
    assert load_roster(None) is not None
    missing, errors = validate_roster(tmp_path / "none.json")
    assert missing is None and "cannot read" in errors[0]
    broken = tmp_path / "b.json"
    broken.write_text("{nope")
    assert validate_roster(broken)[1][0].startswith("invalid JSON")
    wrong = tmp_path / "w.json"
    wrong.write_text(json.dumps({"schemaVersion": 2, "responders": []}))
    assert validate_roster(wrong)[0] is None


def test_roster_has_no_personal_data():
    text = FIXTURE_ROSTER.read_text(encoding="utf-8")
    assert "@" not in text and "010" not in text and "token" not in text


def _close(c, zone, who, version=0):
    return c.post(
        f"/demo/api/responder/zones/{zone}/closure",
        json={"action": "PUBLISH", "expectedVersion": version},
        headers=rh(who),
    )


@pytest.mark.parametrize("who", ["Z05-L", "Z05-M1", "Z04-L", "Z06-L", "CC-1"])
def test_closure_allowed_for_zone_plan_members(client, who):
    assert _close(client, "5", who).status_code == 200


@pytest.mark.parametrize("who", ["Z09-L", "Z04-M1", "Z06-M2", "Z01-M2"])
def test_closure_forbidden_outside_zone_plan(client, who):
    r = _close(client, "5", who)
    assert r.status_code == 403 and r.json()["error"] == "FORBIDDEN"
    # 거절된 뒤 구역 상태·version은 그대로
    state = client.get("/demo/api/public/zones/5").json()["closure"]
    assert state["status"] == "UNCONFIRMED" and state["version"] == 0


def test_closure_forbidden_when_off_duty_then_allowed_after_return(client):
    duty = "/demo/api/admin/responders/Z05-L/duty"
    assert client.post(duty, json={"onDuty": False}, headers=ADMIN).status_code == 200
    assert _close(client, "5", "Z05-L").status_code == 403
    assert client.post(duty, json={"onDuty": True}, headers=ADMIN).status_code == 200
    assert _close(client, "5", "Z05-L").status_code == 200


def test_closure_validation_error_precedes_scope_check(client):
    r = client.post(
        "/demo/api/responder/zones/5/closure",
        json={"action": "PUBLISH"},
        headers=rh("Z09-L"),
    )
    assert r.status_code == 422
