import json
import logging
import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye import auth
from app.ripeye.roster import FIXTURE_ROSTER

SECRET = "s" * 40
ADMIN = {"Authorization": "Bearer admin-tok"}
SHARED = "resp-tok"
PIN = "123456"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    def build(secret=SECRET, legacy=True, default_pin=PIN, personal_pin=None):
        monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
        monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", SHARED)
        for key, value in {
            "RIPEYE_JWT_SECRET": secret,
            "RIPEYE_DEFAULT_PIN": default_pin,
            "RIPEYE_LEGACY_RESPONDER_AUTH": "true" if legacy else "false",
        }.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        if personal_pin:
            data = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
            for r in data["responders"]:
                if r["id"] == "Z05-L":
                    r["pin"] = personal_pin
            path = tmp_path / "roster.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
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


def login(client, rid="Z05-L", pin=PIN):
    return client.post("/demo/api/responder/login", json={"responderId": rid, "pin": pin})


def token_of(client, rid="Z05-L"):
    res = login(client, rid)
    assert res.status_code == 200, res.text
    return res.json()["accessToken"]


def dispatched(client, zone="5"):
    body = {"zoneId": zone, "kind": "person_in_rip"}
    rid = client.post("/demo/api/admin/requests", json=body, headers=ADMIN).json()["requestId"]
    url = f"/demo/api/admin/requests/{rid}/dispatch"
    assert client.post(url, json={"expectedVersion": 0}, headers=ADMIN).status_code == 200
    return rid


def test_login_issues_jwt_with_expected_claims(client):
    res = login(client)
    body = res.json()
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    assert body["responder"] == {"id": "Z05-L", "role": "조장", "zoneId": "5", "name": "5구역 조장"}
    claims = jwt.decode(body["accessToken"], SECRET, algorithms=["HS256"], audience=auth.AUDIENCE)
    assert claims["sub"] == "Z05-L" and claims["role"] == "조장" and claims["zoneId"] == "5"
    assert claims["exp"] - claims["iat"] == 43200
    assert "pin" not in json.dumps(body) and "token" not in body["responder"]


def test_wrong_pin_and_unknown_id_give_identical_401(client):
    a = login(client, pin="000000")
    b = login(client, rid="NOBODY")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_personal_pin_overrides_default(make_client):
    with make_client(personal_pin="987654") as c:
        assert login(c, pin=PIN).status_code == 401
        assert login(c, pin="987654").status_code == 200


def test_no_pin_configured_means_nobody_can_log_in(make_client):
    with make_client(default_pin=None) as c:
        assert login(c, pin="anything").status_code == 401


def test_jwt_works_on_all_responder_apis(client):
    token = token_of(client)
    rid = dispatched(client)
    h = bearer(token)
    inbox = client.get("/demo/api/responder/inbox", headers=h).json()
    assert inbox["responderId"] == "Z05-L"
    assert [r["requestId"] for r in inbox["requests"]] == [rid]
    assert client.post(f"/demo/api/responder/requests/{rid}/ack", headers=h).status_code == 200
    closure = {"action": "PUBLISH", "expectedVersion": 0}
    assert (
        client.post("/demo/api/responder/zones/5/closure", json=closure, headers=h).status_code
        == 200
    )
    assert client.post(f"/demo/api/responder/requests/{rid}/release", headers=h).status_code == 200


def test_x_responder_id_cannot_be_forged_with_jwt(client):
    rid = dispatched(client)
    mine = {**bearer(token_of(client, "Z05-L")), "X-Responder-Id": "Z09-L"}
    # 헤더가 Z09-L이어도 Z05-L로 처리된다: 인박스는 Z05-L의 것, ack도 Z05-L 이름으로 기록
    assert client.get("/demo/api/responder/inbox", headers=mine).json()["responderId"] == "Z05-L"
    done = client.post(f"/demo/api/responder/requests/{rid}/ack", headers=mine)
    assert done.status_code == 200 and done.json()["ackedBy"] == "Z05-L"
    # 다른 구역 담당자의 JWT로는 이 요청을 확인·해제할 수 없다
    other = bearer(token_of(client, "Z09-L"))
    assert (
        client.post(f"/demo/api/responder/requests/{rid}/release", headers=other).status_code == 403
    )


def test_forged_tokens_are_rejected(client):
    now = datetime.now(UTC)
    base = {"sub": "Z05-L", "role": "조장", "zoneId": "5", "aud": auth.AUDIENCE}

    def sign(claims, key=SECRET, alg="HS256"):
        return jwt.encode(claims, key, algorithm=alg)

    expired = sign({**base, "iat": int((now - timedelta(hours=13)).timestamp()),
                    "exp": int((now - timedelta(hours=1)).timestamp())})  # fmt: skip
    valid = {
        **base,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    tampered = token_of(client).rsplit(".", 1)[0] + ".AAAA"
    none_alg = (
        "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0."
        + jwt.utils.base64url_encode(json.dumps(valid).encode()).decode()
        + "."
    )
    cases = {
        "expired": expired,
        "tampered": tampered,
        "alg_none": none_alg,
        "other_secret": sign(valid, key="x" * 40),
        "wrong_audience": sign({**valid, "aud": "someone-else"}),
        "no_exp": sign({k: v for k, v in valid.items() if k != "exp"}),
        "unknown_sub": sign({**valid, "sub": "NOBODY"}),
        "hs512": sign(valid, alg="HS512"),
    }
    for name, tok in cases.items():
        res = client.get("/demo/api/responder/inbox", headers=bearer(tok))
        assert res.status_code == 401, name
    assert client.get("/demo/api/responder/inbox", headers=bearer(sign(valid))).status_code == 200


def test_admin_token_and_garbage_are_rejected(client):
    for h in (ADMIN, bearer("a.b.c"), bearer(""), {}):
        assert client.get("/demo/api/responder/inbox", headers=h).status_code == 401
    # 담당자 JWT로는 관리자 API를 쓸 수 없다
    assert client.get("/demo/api/admin/zones", headers=bearer(token_of(client))).status_code == 401


def test_login_unavailable_without_secret_but_legacy_still_works(make_client):
    with make_client(secret=None) as c:
        res = login(c)
        assert res.status_code == 503 and res.json()["error"] == "LOGIN_UNAVAILABLE"
        legacy = {"Authorization": f"Bearer {SHARED}", "X-Responder-Id": "Z05-L"}
        assert c.get("/demo/api/responder/inbox", headers=legacy).status_code == 200
        # 비밀키가 없으면 JWT 모양 토큰은 전부 거부
        assert c.get("/demo/api/responder/inbox", headers=bearer("a.b.c")).status_code == 401


def test_legacy_auth_default_on_and_can_be_disabled(make_client):
    legacy = {"Authorization": f"Bearer {SHARED}", "X-Responder-Id": "Z05-L"}
    with make_client() as c:
        assert c.get("/demo/api/responder/inbox", headers=legacy).status_code == 200
    with make_client(legacy=False) as c:
        assert c.get("/demo/api/responder/inbox", headers=legacy).status_code == 401
        assert c.get("/demo/api/responder/inbox", headers=bearer(token_of(c))).status_code == 200


def test_lockout_after_five_failures_and_retry_after(client):
    for _ in range(5):
        assert login(client, pin="000000").status_code == 401
    locked = login(client, pin=PIN)  # 올바른 PIN이어도 잠금 중에는 거부
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) >= 1
    assert login(client, rid="Z09-L").status_code == 200  # 다른 담당자는 영향 없음


def test_lockout_expires_and_success_resets_counter():
    now = [0.0]
    guard = auth.LoginGuard(clock=lambda: now[0])
    for _ in range(4):
        guard.failed("Z05-L")
    assert guard.locked_for("Z05-L") == 0  # 4회까지는 잠금 아님
    guard.succeeded("Z05-L")
    for _ in range(5):
        guard.failed("Z05-L")
    assert guard.locked_for("Z05-L") > 0
    now[0] = 61.0
    assert guard.locked_for("Z05-L") == 0


def test_secrets_never_appear_in_responses_or_logs(client, caplog):
    with caplog.at_level(logging.DEBUG):
        login(client, pin="654321")
        token = token_of(client)
        client.get("/demo/api/responder/inbox", headers=bearer(token))
        client.get("/demo/api/responder/inbox", headers=bearer(token + "x"))
        overview = client.get("/demo/api/admin/responders", headers=ADMIN).text
        duty = client.post(
            "/demo/api/admin/responders/Z05-L/duty", json={"onDuty": True}, headers=ADMIN
        ).text
    blob = caplog.text + overview + duty
    for secret in (PIN, "654321", SECRET, token):
        assert secret not in blob
    assert '"pin"' not in overview and '"pin"' not in duty


def test_login_body_validation(client):
    url = "/demo/api/responder/login"
    bad_bodies = [
        {},
        {"responderId": "Z05-L"},
        {"responderId": "Z05-L", "pin": 123456},
        {"responderId": "", "pin": PIN},
        {"responderId": "Z05-L", "pin": PIN, "x": 1},
    ]
    for body in bad_bodies:
        assert client.post(url, json=body).status_code == 422, body


def test_login_and_jwt_inbox_latency(client):
    t = time.perf_counter()
    for _ in range(200):
        assert login(client).status_code == 200
    login_ms = (time.perf_counter() - t) * 1000 / 200
    h = bearer(token_of(client))
    lat = []
    for _ in range(300):
        t = time.perf_counter()
        client.get("/demo/api/responder/inbox", headers=h)
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    p95 = lat[int(len(lat) * 0.95)]
    print(f"login mean {login_ms:.2f} ms, jwt inbox p95 {p95:.2f} ms")
    assert login_ms < 50 and p95 < 20
