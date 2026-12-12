import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import _escalation_ticker, app
from app.ripeye.roster import FIXTURE_ROSTER, load_roster
from app.ripeye.state import RipeyeState

T0 = datetime(2026, 12, 12, 5, 0, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def at(self, seconds):
        self.now = T0 + timedelta(seconds=seconds)


@pytest.fixture
def env():
    clock = FakeClock()
    state = RipeyeState(None, clock=clock, roster=load_roster(None))
    return clock, state


def dispatch(state, zone="5"):
    rid = state.requests.create(zone, "person_in_rip", "t")["requestId"]
    plan = [(stage, r.id, r.role) for stage, r in state.roster.plan(zone)]
    state.requests.transition(rid, "dispatch", None, "admin", recipients=plan)
    return rid


@pytest.mark.parametrize(
    ("elapsed", "stage", "exhausted"),
    [(0, 1, False), (19.9, 1, False), (20.0, 2, False), (39.9, 2, False),
     (40.0, 3, False), (59.9, 3, False), (60.0, 3, True), (500, 3, True)],
)  # fmt: skip
def test_stage_timeline(env, elapsed, stage, exhausted):
    clock, state = env
    rid = dispatch(state)
    clock.at(elapsed)
    got = state.requests.get(rid)
    assert (got["stage"], got["escalationExhausted"]) == (stage, exhausted)
    assert (
        got["status"] == "dispatched" and got["version"] == 1
    )  # 단계 전이는 version을 올리지 않는다


def test_deadline_and_server_now(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(5)
    got = state.requests.get(rid)
    assert got["stageStartedAt"] == "2026-12-12T05:00:00Z"
    assert got["stageDeadlineAt"] == "2026-12-12T05:00:20Z"
    assert got["serverNow"] == "2026-12-12T05:00:05Z"
    clock.at(60)
    assert state.requests.get(rid)["stageDeadlineAt"] is None  # 소진 후 마감 없음


def test_recipients_become_sent_only_when_their_stage_starts(env):
    clock, state = env
    rid = dispatch(state)
    neighbor = "Z04-L"
    assert state.requests.inbox(neighbor) == []
    clock.at(19.9)
    assert state.requests.inbox(neighbor) == []
    clock.at(20.0)
    items = state.requests.inbox(neighbor)
    assert len(items) == 1 and items[0]["requestId"] == rid and items[0]["stage"] == 2
    assert state.requests.inbox("CC-1") == []
    clock.at(40.0)
    assert state.requests.inbox("CC-1")[0]["recipientState"] == "received"
    sent = {r["responderId"]: r["sentAt"] for r in state.requests.get(rid)["recipients"]}
    assert sent["Z05-L"] == "2026-12-12T05:00:00Z"
    assert sent["Z04-L"] == "2026-12-12T05:00:20Z" and sent["CC-1"] == "2026-12-12T05:00:40Z"


def test_events_record_each_escalation(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(70)
    events = state.requests.get(rid)["events"]
    notes = [(e["note"], e["stage"], e["at"]) for e in events if "note" in e]
    assert notes == [
        ("escalated to stage 2", 2, "2026-12-12T05:00:20Z"),
        ("escalated to stage 3", 3, "2026-12-12T05:00:40Z"),
        ("escalation exhausted", 3, "2026-12-12T05:01:00Z"),
    ]
    state.requests.tick()  # 이미 소진: 기록이 늘지 않는다
    assert len(state.requests.get(rid)["events"]) == len(events)


def test_ack_stops_escalation_and_records_stage(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(25)  # stage 2
    acked = state.requests.ack_by(rid, "Z04-L", None)
    assert (acked["ackedStage"], acked["ackedBy"], acked["stage"]) == (2, "Z04-L", 2)
    clock.at(500)
    after = state.requests.get(rid)
    assert (after["stage"], after["escalationExhausted"], after["stageDeadlineAt"]) == (
        2,
        False,
        None,
    )


def test_ack_just_before_deadline_stays_stage_1(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(19.9)
    assert state.requests.ack_by(rid, "Z05-L", None)["ackedStage"] == 1


def test_ack_by_earlier_stage_recipient_still_valid_after_escalation(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(45)
    assert state.requests.ack_by(rid, "Z05-M2", None)["ackedStage"] == 3


def test_concurrent_ack_around_deadline_confirms_once(env):
    clock, state = env
    rid = dispatch(state)
    clock.at(19.95)
    ids = ["Z05-L", "Z05-M1", "Z05-M2", "Z05-M3"]

    def go(i):
        if i % 8 == 0:
            clock.at(20.05)  # 경계를 넘나드는 시계
        return state.requests.ack_by(rid, ids[i % 4], None)["ackedBy"]

    with ThreadPoolExecutor(64) as pool:
        winners = set(pool.map(go, range(64)))
    final = state.requests.get(rid)
    assert len(winners) == 1 and final["status"] == "acked" and final["version"] == 2


def test_zone_without_roster_members_still_escalates_without_error(env):
    clock, state = env
    rid = dispatch(state, zone="A")  # A·B는 명단 없음
    clock.at(100)
    got = state.requests.get(rid)
    # 구역 담당·인접 조장이 없어도 통제소(3단계)는 받고, 에러 없이 소진까지 간다
    assert [(r["responderId"], r["stage"]) for r in got["recipients"]] == [("CC-1", 3)]
    assert got["escalationExhausted"] is True


def test_configurable_seconds():
    clock = FakeClock()
    state = RipeyeState(None, clock=clock, roster=load_roster(None), escalation_seconds=2.0)
    rid = dispatch(state)
    clock.at(2)
    assert state.requests.get(rid)["stage"] == 2


def test_tick_cost_for_1000_requests(env):
    clock, state = env
    book = state.requests
    for i in range(1000):
        book._items[f"X{i}"] = _dispatched(i, clock)
    start = time.perf_counter()
    for _ in range(100):
        book.tick()
    per = (time.perf_counter() - start) / 100 * 1000
    print(f"tick over {len(book._items)} requests: {per:.3f}ms")
    assert per < 5


def _dispatched(i, clock):
    from app.ripeye.requests import Request

    r = Request(f"X{i}", str(i % 15 + 1), "person_in_rip", "2026-12-12T05:00:00Z")
    r.status, r.stage, r.stage_started = "dispatched", 1, clock()
    return r


def test_ticker_task_runs_and_cancels_cleanly(monkeypatch):
    calls = []

    class Fake:
        class requests:
            @staticmethod
            def tick():
                calls.append(1)

    async def run():
        real_sleep = asyncio.sleep

        async def fast(_):
            await real_sleep(0.001)

        monkeypatch.setattr("app.main.asyncio.sleep", fast)
        task = asyncio.create_task(_escalation_ticker(Fake))
        await real_sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(calls) >= 3


def test_ticker_survives_tick_errors(monkeypatch, caplog):
    class Boom:
        class requests:
            @staticmethod
            def tick():
                raise RuntimeError("boom")

    async def run():
        real_sleep = asyncio.sleep

        async def fast(_):
            await real_sleep(0.001)

        monkeypatch.setattr("app.main.asyncio.sleep", fast)
        task = asyncio.create_task(_escalation_ticker(Boom))
        await real_sleep(0.02)
        alive = not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return alive

    assert asyncio.run(run()) is True
    assert "escalation tick failed" in caplog.text


def test_server_uses_configured_seconds_and_shuts_down(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "a")
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "r")
    monkeypatch.setenv("RIPEYE_ESCALATION_SECONDS", "0.2")
    get_settings.cache_clear()
    admin = {"Authorization": "Bearer a"}
    with TestClient(app) as c:
        c.post(
            "/demo/api/admin/requests", json={"zoneId": "5", "kind": "person_in_rip"}, headers=admin
        )
        c.post(
            "/demo/api/admin/requests/R-0001/dispatch", json={"expectedVersion": 0}, headers=admin
        )
        assert c.get("/demo/api/admin/requests/R-0001", headers=admin).json()["stage"] == 1
        time.sleep(0.5)
        assert c.get("/demo/api/admin/requests/R-0001", headers=admin).json()["stage"] == 3
    get_settings.cache_clear()
    assert json.loads(FIXTURE_ROSTER.read_text(encoding="utf-8"))["schemaVersion"] == 1
