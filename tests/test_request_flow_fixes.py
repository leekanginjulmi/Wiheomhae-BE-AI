from collections import Counter

import pytest

from app.ripeye.bundle import FIXTURE_BUNDLE, load_bundle
from app.ripeye.roster import load_roster
from app.ripeye.state import RipeyeState
from tests.test_playback import Clock, bundle_data, write_bundle


@pytest.fixture
def st(tmp_path):
    clock = Clock()
    loaded = load_bundle(str(write_bundle(tmp_path, bundle_data())))
    return clock, RipeyeState(loaded, clock=clock, roster=load_roster(None))


def _release(state, request_id):
    version = state.requests.get(request_id)["version"]
    return state.requests.force_release(request_id, version, "test")


def _zone4(state):
    return state.requests.all("4")


def test_admin_release_stops_auto_recreate_during_playback(st):
    clock, state = st
    state.control_playback("4", "start", True)
    clock.at(3)
    state.sync_playback()
    first = _zone4(state)
    assert len(first) == 1
    _release(state, first[0]["requestId"])
    for t in range(4, 31):  # 프레임 1(확인 우선)이 여러 번 돌아와도
        clock.at(t)
        state.sync_playback()
    assert len(_zone4(state)) == 1 and _zone4(state)[0]["status"] == "released"


def test_restart_playback_allows_requests_again(st):
    clock, state = st
    state.control_playback("4", "start", True)
    clock.at(3)
    state.sync_playback()
    _release(state, _zone4(state)[0]["requestId"])
    clock.at(40)
    state.control_playback("4", "start", True)  # 새로 시작
    clock.at(43)
    state.sync_playback()
    assert [r["status"] for r in _zone4(state)] == ["released", "open"]


def test_reselecting_scene_allows_request_again(st):
    _, state = st
    state.select_scene("P2")
    only = _zone4(state)
    assert len(only) == 1
    _release(state, only[0]["requestId"])
    state.select_scene("P1")
    assert len(_zone4(state)) == 1
    state.select_scene("P2")
    assert [r["status"] for r in _zone4(state)] == ["released", "open"]


def test_field_release_does_not_block_auto_requests(st):
    clock, state = st
    state.control_playback("4", "start", True)
    clock.at(3)
    state.sync_playback()
    rid = _zone4(state)[0]["requestId"]
    plan = [(s, r.id, r.role) for s, r in state.roster.plan("4")]
    state.requests.transition(rid, "dispatch", 0, "admin", recipients=plan)
    state.requests.ack_by(rid, "Z04-L", None)
    state.requests.release_by(rid, "Z04-L", None)
    clock.at(12)  # 다음 바퀴의 확인 우선 프레임
    state.sync_playback()
    assert [r["status"] for r in _zone4(state)] == ["released", "open"]


def _dispatch(state, zone):
    created = state.requests.create(zone, "person_in_rip", "admin")
    plan = [(s, r.id, r.role) for s, r in state.roster.plan(zone)]
    return state.requests.transition(created["requestId"], "dispatch", 0, "admin", recipients=plan)


def test_legacy_zone_dispatch_reaches_control_center_immediately():
    state = RipeyeState(load_bundle(str(FIXTURE_BUNDLE)), roster=load_roster(None))
    out = _dispatch(state, "A")
    assert out["stage"] == 3
    assert [(r["responderId"], r["state"]) for r in out["recipients"]] == [("CC-1", "sent")]
    assert out["events"][-1]["stage"] == 3
    inbox = state.requests.inbox("CC-1")
    assert len(inbox) == 1 and inbox[0]["recipientState"] == "received"


def test_numbered_zone_dispatch_is_unchanged():
    state = RipeyeState(load_bundle(str(FIXTURE_BUNDLE)), roster=load_roster(None))
    out = _dispatch(state, "5")
    assert out["stage"] == 1
    assert Counter(r["stage"] for r in out["recipients"]) == {1: 4, 2: 2, 3: 1}
    states = {r["stage"]: r["state"] for r in out["recipients"]}
    assert states == {1: "sent", 2: "queued", 3: "queued"}
