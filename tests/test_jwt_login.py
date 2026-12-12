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
from tests.auth_helpers import PIN, PIN_HASH, SECRET, token_for

ADMIN = {"Authorization": "Bearer admin-tok"}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    def build(secret=SECRET, default_hash=PIN_HASH, personal_pin=None):
        monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "admin-tok")
        for key, value in {
            "RIPEYE_JWT_SECRET": secret,
            "RIPEYE_DEFAULT_PIN_HASH": default_hash,
        }.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        if personal_pin:
            data = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
            for r in data["responders"]:
                if r["id"] == "Z05-L":
                    r["pinHash"] = auth.hash_pin(personal_pin, iterations=1000)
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
    assert "pin" not in json.dumps(body).lower().replace("accesstoken", "")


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
    with make_client(default_hash=None) as c:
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


def test_x_responder_id_header_is_ignored(client):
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
        "hs512": sign(valid, key=SECRET * 2, alg="HS512"),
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


def test_without_secret_login_is_503_and_responder_apis_are_closed(make_client):
    with make_client(secret=None) as c:
        res = login(c)
        assert res.status_code == 503 and res.json()["error"] == "LOGIN_UNAVAILABLE"
        assert (
            c.get("/demo/api/responder/inbox", headers=bearer(token_for("Z05-L"))).status_code
            == 401
        )


def test_old_shared_token_and_header_are_gone(client):
    old = {"Authorization": "Bearer resp-tok", "X-Responder-Id": "Z05-L"}
    assert client.get("/demo/api/responder/inbox", headers=old).status_code == 401


def test_pin_hash_format_and_verification():
    stored = auth.hash_pin("4321", iterations=1000)
    assert stored.startswith("pbkdf2_sha256$1000$") and "4321" not in stored
    assert auth.is_valid_pin_hash(stored) and auth.verify_pin(stored, "4321")
    assert not auth.verify_pin(stored, "4322")
    assert auth.hash_pin("4321", iterations=1000) != stored  # 솔트가 달라 매번 다른 값
    for bad in (
        None,
        "",
        "plain",
        "pbkdf2_sha256$1$zz$yy",
        "pbkdf2_sha256$99999999$" + "a" * 32 + "$" + "b" * 64,
    ):
        assert not auth.verify_pin(bad, "4321"), bad
    assert not auth.is_valid_pin_hash("pbkdf2_sha256$99999999$" + "a" * 32 + "$" + "b" * 64)


def test_roster_with_plain_pin_or_old_token_field_is_rejected(tmp_path):
    from app.ripeye.roster import validate_roster

    for field, value in (("pin", "123456"), ("token", "x"), ("pinHash", "plain")):
        data = json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))
        data["responders"][0][field] = value
        path = tmp_path / f"{field}.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        roster, problems = validate_roster(path)
        assert roster is None and problems, field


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
    for secret in (PIN, "654321", SECRET, token, PIN_HASH):
        assert secret not in blob
    assert "pinHash" not in overview and "pinHash" not in duty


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


def test_login_and_jwt_inbox_latency(make_client):
    # 운영과 같은 반복 횟수(120,000)의 PIN 해시로 로그인 비용을 잰다.
    with make_client(default_hash=auth.hash_pin(PIN)) as c:
        t = time.perf_counter()
        for _ in range(50):
            assert login(c).status_code == 200
        login_ms = (time.perf_counter() - t) * 1000 / 50
        h = bearer(token_of(c))
        lat = []
        for _ in range(300):
            t = time.perf_counter()
            c.get("/demo/api/responder/inbox", headers=h)
            lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    p95 = lat[int(len(lat) * 0.95)]
    print(f"login mean {login_ms:.2f} ms, jwt inbox p95 {p95:.2f} ms")
    assert login_ms < 100 and p95 < 20


def test_hash_pin_tool(monkeypatch, capsys):
    from app.ripeye import hash_pin

    answers = iter(["654321", "654321"])
    monkeypatch.setattr("getpass.getpass", lambda _: next(answers))
    assert hash_pin.main() == 0
    printed = capsys.readouterr().out.strip()
    assert auth.is_valid_pin_hash(printed) and auth.verify_pin(printed, "654321")
    assert "654321" not in printed
    for pair in (["12", "12"], ["654321", "654322"]):
        queue = list(pair)
        monkeypatch.setattr("getpass.getpass", lambda _, q=queue: q.pop(0))
        assert hash_pin.main() == 1
