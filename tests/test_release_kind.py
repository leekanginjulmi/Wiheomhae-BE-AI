import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

ADMIN = {"Authorization": "Bearer adm"}


def resp(rid):
    return {"Authorization": "Bearer r", "X-Responder-Id": rid}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "adm")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "r")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def make(client, zone="5", kind="person_in_rip"):
    body = {"zoneId": zone, "kind": kind}
    return client.post("/demo/api/admin/requests", json=body, headers=ADMIN).json()["requestId"]


def dispatch(client, rid):
    return client.post(
        f"/demo/api/admin/requests/{rid}/dispatch", json={"expectedVersion": 0}, headers=ADMIN
    )


def release_fields(req):
    return (req["releasedBy"], req["releaseKind"], req["releaseReason"])


def test_field_release_is_recorded_as_field_completed(client):
    rid = make(client)
    dispatch(client, rid)
    client.post(f"/demo/api/responder/requests/{rid}/ack", headers=resp("Z05-L"))
    out = client.post(f"/demo/api/responder/requests/{rid}/release", headers=resp("Z05-L")).json()
    assert out["status"] == "released" and out["releasedAt"]
    assert release_fields(out) == ("Z05-L", "field_completed", None)
    again = client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()
    assert release_fields(again) == ("Z05-L", "field_completed", None)


def test_admin_override_records_who_why_and_when(client):
    rid = make(client)
    dispatch(client, rid)
    url = f"/demo/api/admin/requests/{rid}/release"
    out = client.post(
        url, json={"expectedVersion": 1, "reason": "  오경보로 확인  "}, headers=ADMIN
    ).json()
    assert out["status"] == "released" and out["releasedAt"]
    assert release_fields(out) == ("admin", "admin_override", "오경보로 확인")  # 앞뒤 공백 제거
    last = out["events"][-1]
    assert last["actor"] == "admin" and last["reason"] == "오경보로 확인"
    assert "오경보로 확인" in last["note"]


def test_unreleased_requests_have_null_release_fields(client):
    rid = make(client)
    assert release_fields(client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()) == (
        None,
        None,
        None,
    )
    dispatch(client, rid)
    assert release_fields(client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()) == (
        None,
        None,
        None,
    )
    client.post(f"/demo/api/responder/requests/{rid}/ack", headers=resp("Z05-L"))
    acked = client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()
    assert acked["status"] == "acked" and release_fields(acked) == (None, None, None)


@pytest.mark.parametrize(
    "reason", [None, "", "   ", "\n\t", "가" * 201, 123, True, ["x"], {"a": 1}]
)
def test_invalid_reason_is_422_and_request_stays_open(client, reason):
    rid = make(client)
    url = f"/demo/api/admin/requests/{rid}/release"
    body = {"expectedVersion": 0} if reason is None else {"expectedVersion": 0, "reason": reason}
    assert client.post(url, json=body, headers=ADMIN).status_code == 422
    assert client.get(f"/demo/api/admin/requests/{rid}", headers=ADMIN).json()["status"] == "open"


def test_reason_of_200_chars_is_accepted_and_auth_comes_first(client):
    rid = make(client)
    url = f"/demo/api/admin/requests/{rid}/release"
    assert client.post(url, json={"expectedVersion": 0, "reason": "가" * 200}).status_code == 401
    ok = client.post(url, json={"expectedVersion": 0, "reason": "가" * 200}, headers=ADMIN)
    assert ok.status_code == 200 and len(ok.json()["releaseReason"]) == 200
    # 인증이 본문 검증보다 먼저
    assert client.post(url, json={}).status_code == 401


def test_existing_fields_unchanged_and_override_allows_new_request(client):
    rid = make(client)
    dispatch(client, rid)
    out = client.post(
        f"/demo/api/admin/requests/{rid}/release",
        json={"expectedVersion": 1, "reason": "정리"},
        headers=ADMIN,
    ).json()
    for key in (
        "requestId",
        "zoneId",
        "kind",
        "status",
        "stage",
        "version",
        "events",
        "recipients",
    ):
        assert key in out
    assert out["version"] == 2 and out["status"] == "released"
    assert make(client) != rid  # 구역이 다시 열림
