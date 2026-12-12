import logging
import math

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.main import app

ADMIN = {"Authorization": "Bearer admin-tok"}


@pytest.fixture
def make_client(monkeypatch):
    def build(admin="admin-tok", responder="resp-tok"):
        monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", admin)
        monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", responder)
        get_settings.cache_clear()
        return TestClient(app)

    yield build
    get_settings.cache_clear()


def _new_request(c, zone="5"):
    r = c.post(
        "/demo/api/admin/requests", json={"zoneId": zone, "kind": "person_in_rip"}, headers=ADMIN
    )
    return r.json()["requestId"]


@pytest.mark.parametrize("reason", ["a\nINFO fake", "a\rb", "a\x00b", "a\tb", "a b"])
def test_release_reason_rejects_control_characters(make_client, reason):
    with make_client() as c:
        rid = _new_request(c)
        r = c.post(
            f"/demo/api/admin/requests/{rid}/release",
            json={"expectedVersion": 0, "reason": reason},
            headers=ADMIN,
        )
        assert r.status_code == 422


def test_release_reason_allows_normal_text(make_client):
    with make_client() as c:
        rid = _new_request(c)
        r = c.post(
            f"/demo/api/admin/requests/{rid}/release",
            json={"expectedVersion": 0, "reason": "  현장 확인 불가, 오탐 처리 (5구역)  "},
            headers=ADMIN,
        )
        assert r.status_code == 200
        assert r.json()["releaseReason"] == "현장 확인 불가, 오탐 처리 (5구역)"


@pytest.mark.parametrize("value", [math.inf, math.nan, 0, -1, 86401])
def test_escalation_seconds_rejects_unusable_values(value):
    with pytest.raises(ValidationError):
        Settings(ripeye_escalation_seconds=value)


def test_escalation_seconds_upper_bound_allowed():
    assert Settings(ripeye_escalation_seconds=86400).ripeye_escalation_seconds == 86400


def test_same_admin_and_responder_token_disables_shared_responder_token(make_client, caplog):
    with caplog.at_level(logging.ERROR, logger="ripeye"):
        with make_client(admin="same-tok", responder="same-tok") as c:
            h = {"Authorization": "Bearer same-tok", "X-Responder-Id": "CC-1"}
            assert c.get("/demo/api/responder/inbox", headers=h).status_code == 401
            admin = {"Authorization": "Bearer same-tok"}
            assert c.get("/demo/api/admin/zones", headers=admin).status_code == 200
    assert "equals RIPEYE_ADMIN_TOKEN" in caplog.text


def test_placeholder_tokens_are_logged(make_client, caplog):
    with caplog.at_level(logging.ERROR, logger="ripeye"):
        with make_client(admin="change-me", responder="change-me-too"):
            pass
    assert caplog.text.count("well-known placeholder") == 2


def test_security_headers_on_api_404_and_static(make_client, monkeypatch, tmp_path):
    (tmp_path / "admin.html").write_text("<h1>x</h1>", encoding="utf-8")
    monkeypatch.setenv("RIPEYE_WEB_DIR", str(tmp_path))
    with make_client() as c:
        paths = ["/demo/api/public/zones/5", "/demo/api/public/zones/99", "/demo/admin.html"]
        for path in paths:
            h = c.get(path).headers
            assert h["x-content-type-options"] == "nosniff", path
            assert h["x-frame-options"] == "DENY", path
            assert h["referrer-policy"] == "no-referrer", path
