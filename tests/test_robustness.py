"""결함·메모리 점검(이슈 #40): 재현 테스트와 상한 검증."""

import gc
import threading
import time
import tracemalloc
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.errors import ApiError
from app.ripeye.requests import MAX_REQUESTS
from app.ripeye.roster import load_roster
from app.ripeye.state import RipeyeState

ADMIN = {"Authorization": "Bearer adm"}
T0 = datetime(2026, 12, 12, 5, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def at(self, s):
        self.now = T0 + timedelta(seconds=s)


def make_state():
    clock = Clock()
    return clock, RipeyeState(None, clock=clock, roster=load_roster(None))


def dispatch(state, zone="5", kind="person_in_rip"):
    rid = state.requests.create(zone, kind, "t")["requestId"]
    plan = [(s, r.id, r.role) for s, r in state.roster.plan(zone)]
    state.requests.transition(rid, "dispatch", None, "admin", recipients=plan)
    return rid


# --- 결함 1: 아무도 확인하지 않으면 구역이 영구히 막힌다 -------------------
def test_unacknowledged_request_blocked_zone_until_admin_override():
    clock, state = make_state()
    rid = dispatch(state)
    clock.at(500)  # 소진 후에도 미확인
    assert state.requests.get(rid)["escalationExhausted"] is True
    with pytest.raises(ApiError) as dup:
        state.requests.create("5", "person_in_rip", "t")
    assert dup.value.extra["existingRequestId"] == rid
    out = state.requests.force_release(
        rid, None, "테스트 종료"
    )  # 수정: 관리자가 강제 종료할 수 있다
    assert out["status"] == "released" and out["version"] == 2
    assert out["events"][-1]["actor"] == "admin" and "admin" in out["events"][-1]["note"]
    assert state.requests.create("5", "person_in_rip", "t")["requestId"] != rid


@pytest.mark.parametrize("stage", ["open", "dispatched", "acked"])
def test_force_release_from_any_unreleased_state(stage):
    _, state = make_state()
    if stage == "open":
        rid = state.requests.create("5", "person_in_rip", "t")["requestId"]
    else:
        rid = dispatch(state)
        if stage == "acked":
            state.requests.ack_by(rid, "Z05-L", None)
    assert state.requests.force_release(rid, None, "테스트 종료")["status"] == "released"
    with pytest.raises(ApiError) as again:
        state.requests.force_release(rid, None, "테스트 종료")
    assert again.value.status_code == 409


def test_force_release_checks_version():
    _, state = make_state()
    rid = dispatch(state)
    with pytest.raises(ApiError) as e:
        state.requests.force_release(rid, 9, "테스트 종료")
    assert e.value.extra["currentVersion"] == 1


def test_admin_release_endpoint(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "adm")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "r")
    get_settings.cache_clear()
    with TestClient(app) as c:
        body = {"zoneId": "5", "kind": "person_in_rip"}
        rid = c.post("/demo/api/admin/requests", json=body, headers=ADMIN).json()["requestId"]
        url = f"/demo/api/admin/requests/{rid}/release"
        assert c.post(url, json={"expectedVersion": 0, "reason": "x"}).status_code == 401
        assert c.post(url, json={}, headers=ADMIN).status_code == 422
        bad = {"expectedVersion": 5, "reason": "정리"}
        assert c.post(url, json=bad, headers=ADMIN).status_code == 409
        ok = c.post(url, json={"expectedVersion": 0, "reason": "정리"}, headers=ADMIN)
        assert ok.status_code == 200 and ok.json()["status"] == "released"
        again = {"expectedVersion": 1, "reason": "정리"}
        assert c.post(url, json=again, headers=ADMIN).status_code == 409
        # 담당자 해제 API와 달리 closure에는 영향이 없다
        assert c.get("/demo/api/public/zones/5").json()["closure"]["version"] == 0
    get_settings.cache_clear()


# --- 점검: 상한과 경계 -------------------------------------------------
def test_events_per_request_stay_at_or_below_8():
    clock, state = make_state()
    rid = dispatch(state)
    clock.at(100)
    state.requests.tick()
    state.requests.force_release(rid, None, "테스트 종료")
    assert len(state.requests.get(rid)["events"]) <= 8


def test_unreleased_requests_are_bounded_by_zone_and_kind():
    """중복 방지 덕에 미해제 요청은 (구역 17 × 종류 2) = 34건을 넘지 못한다."""
    _, state = make_state()
    created = 0
    for _ in range(3):
        for zone in ["A", "B", *map(str, range(1, 16))]:
            for kind in ("person_in_rip", "person_swept"):
                try:
                    state.requests.create(zone, kind, "t")
                    created += 1
                except ApiError:
                    pass
    assert created == 34 and len(state.requests.all()) == 34


def test_clock_going_backwards_does_not_move_or_crash():
    clock, state = make_state()
    rid = dispatch(state)
    clock.at(25)
    assert state.requests.get(rid)["stage"] == 2
    clock.at(-100)  # 시계 역행
    got = state.requests.get(rid)
    assert got["stage"] == 2 and got["status"] == "dispatched"
    clock.at(60)
    assert state.requests.get(rid)["stage"] == 3  # 이후 정상 진행


def test_memory_stays_flat_over_repeated_cycles():
    """tracemalloc으로 파이썬 객체 증가를 직접 잰다(RSS는 OS 압축 때문에 흔들린다)."""
    clock, state = make_state()
    book = state.requests

    def cycle(i):
        zone = str(i % 15 + 1)
        rid = book.create(zone, "person_in_rip", "t")["requestId"]
        plan = [(s, r.id, r.role) for s, r in state.roster.plan(zone)]
        book.transition(rid, "dispatch", None, "a", recipients=plan)
        book.ack_by(rid, f"Z{int(zone):02d}-L", None)
        book.release_by(rid, f"Z{int(zone):02d}-L", None)
        book.inbox(f"Z{int(zone):02d}-M1")

    for i in range(3000):  # 워밍업(시계도 같이 진행): 보관 500건이 여러 번 교체되도록
        cycle(i)
        clock.now += timedelta(milliseconds=5)
    gc.collect()
    tracemalloc.start(1)  # 시작 이후 할당만 집계되므로 같은 조건의 두 구간을 비교한다

    def window():
        for i in range(5000):
            cycle(i)
            clock.now += timedelta(milliseconds=5)
        gc.collect()
        return tracemalloc.get_traced_memory()[0]

    first = window()
    second = window()
    tracemalloc.stop()
    kept = len(book.all())
    growth = second - first
    print(f"2x5000 cycles: {first / 1024:.0f} -> {second / 1024:.0f} KiB (+{growth / 1024:.1f})")
    assert kept <= MAX_REQUESTS
    assert growth < 128 * 1024  # 두 번째 구간에서 늘지 않아야 한다(상한 500건에서 정체)


def test_startup_shutdown_leaves_no_threads_or_tasks(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "adm")
    get_settings.cache_clear()
    # 첫 기동에서 생기는 상주 스레드(요청 처리 풀)는 누수가 아니므로 워밍업 뒤에 기준을 잡는다.
    with TestClient(app) as c:
        assert c.get("/demo/health").status_code == 200
    # 개수가 아니라 "기준 이후 새로 생긴 스레드"를 본다. 앞선 테스트가 남긴 스레드가
    # 이 테스트 도중 정리되거나 늦게 끝나도 결과가 흔들리지 않게 하려는 것이다.
    before = {t.ident for t in threading.enumerate()}
    for _ in range(10):
        with TestClient(app) as c:
            assert c.get("/demo/health").status_code == 200
    get_settings.cache_clear()
    deadline = time.monotonic() + 3.0  # 종료 직후 정리 중인 스레드를 잠시 기다린다
    while True:
        new = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
        if not new or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert not new, f"threads left after shutdown: {[(t.name, t.daemon) for t in new]}"
