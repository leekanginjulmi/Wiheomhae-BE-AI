import json
import shutil
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE, load_bundle, validate_file
from app.ripeye.roster import load_roster
from app.ripeye.state import RipeyeState

TOKEN = "pb-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
T0 = datetime(2026, 12, 12, 5, 0, 0, tzinfo=UTC)
RIP = [0.41, 0.31, 0.66, 0.68]
INSIDE = [0.49, 0.42, 0.54, 0.51]
OUTSIDE = [0.05, 0.8, 0.1, 0.9]


def scene(sid, zone, assessment="RIP_SUSPECTED", dwell=None, inside=False):
    people = [{"bbox": INSIDE if inside else OUTSIDE, "score": None, "inWater": inside}]
    if dwell is not None:
        people[0]["dwellSeconds"] = dwell
    return {
        "sceneId": sid,
        "cameraId": "CAM",
        "zoneId": zone,
        "capturedAt": f"2026-12-12T05:30:{len(sid):02d}Z",
        "mediaPath": "s01.png",
        "inputMode": "SIMULATED",
        "assessment": assessment,
        "rip": {"source": "SIMULATED", "detections": [{"bbox": RIP, "score": None}]},
        "people": {"source": "SIMULATED", "detections": people},
    }


def bundle_data(playbacks=None):
    return {
        "schemaVersion": 1,
        "scenes": [
            scene("P1", "4"),
            scene("P2", "4", "REVIEW_FIRST", dwell=5.0, inside=True),
            scene("P3", "4", "RIP_SUSPECTED"),
            scene("Q1", "9", "REVIEW_FIRST", dwell=1.0, inside=True),
            scene("Q2", "9", "REVIEW_FIRST", dwell=None, inside=True),
            scene("Q3", "9", "REVIEW_FIRST", dwell=3.0, inside=True),
        ],
        "playbacks": playbacks
        if playbacks is not None
        else [
            {"zoneId": "4", "intervalSeconds": 3, "sceneIds": ["P1", "P2", "P3"]},
            {"zoneId": "9", "intervalSeconds": 3, "sceneIds": ["Q1", "Q2", "Q3"]},
        ],
    }


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def at(self, s):
        self.now = T0 + timedelta(seconds=s)


def write_bundle(tmp_path, data):
    shutil.copytree(FIXTURE_BUNDLE.parent, tmp_path / "b")
    path = tmp_path / "b" / "bundle.v1.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def state(tmp_path):
    clock = Clock()
    loaded = load_bundle(str(write_bundle(tmp_path, bundle_data())))
    return clock, RipeyeState(loaded, clock=clock, roster=load_roster(None))


def shown(state, zone):
    scene_ = state.zone_scene(zone)
    return scene_.sceneId if scene_ else None


def test_frames_advance_every_3_seconds_and_loop(state):
    clock, st = state
    st.control_playback("4", "start", True)
    seen = []
    for t in (0, 2.9, 3, 5.99, 6, 8.9, 9, 12):
        clock.at(t)
        seen.append(shown(st, "4"))
    assert seen == ["P1", "P1", "P2", "P2", "P3", "P3", "P1", "P2"]


def test_no_loop_stops_at_last_frame(state):
    clock, st = state
    st.control_playback("4", "start", False)
    clock.at(100)
    assert shown(st, "4") == "P3"
    assert st.playback_status()[0]["frameIndex"] == 2


def test_two_zones_play_independently(state):
    clock, st = state
    st.control_playback("4", "start", True)
    clock.at(2)
    st.control_playback("9", "start", True)  # 구역 9는 2초 늦게 시작
    clock.at(4)
    assert (shown(st, "4"), shown(st, "9")) == ("P2", "Q1")
    clock.at(5)
    assert (shown(st, "4"), shown(st, "9")) == ("P2", "Q2")


def test_stop_returns_to_selected_scene_rule_and_keeps_others(state):
    clock, st = state
    st.control_playback("4", "start", True)
    st.control_playback("9", "start", True)
    clock.at(3)
    st.control_playback("4", "stop", True)
    assert shown(st, "4") is None  # 선택된 장면이 없으므로 비어 있음
    assert shown(st, "9") == "Q2"  # 다른 구역은 계속 재생
    st.select_scene("P1")
    assert shown(st, "4") == "P1"


def test_skipped_frames_still_create_requests(state):
    clock, st = state
    st.control_playback("4", "start", True)
    clock.at(0)
    st.sync_playback()
    assert st.requests.all() == []
    clock.at(8)  # 틱이 늦어 프레임 1(P2: 확인 우선)을 건너뛰고 프레임 2에 도착
    st.sync_playback()
    reqs = st.requests.all()
    assert len(reqs) == 1 and reqs[0]["zoneId"] == "4" and reqs[0]["events"][0]["actor"] == "system"


def test_dwell_rules_in_playback(state):
    clock, st = state
    st.control_playback("9", "start", False)
    clock.at(0)  # Q1 dwell 1초
    st.sync_playback()
    assert st.requests.all() == []
    clock.at(3)  # Q2 dwell 없음
    st.sync_playback()
    assert st.requests.all() == []
    clock.at(6)  # Q3 dwell 3초(경계)
    st.sync_playback()
    assert len(st.requests.all()) == 1


def test_long_gap_evaluates_only_last_lap(state):
    clock, st = state
    st.control_playback("9", "start", True)
    clock.at(3 * 3 * 100 + 6)  # 한 바퀴를 훨씬 넘겨 밀림: 오류 없이 마지막 한 바퀴만 평가
    st.sync_playback()
    assert len(st.requests.all()) == 1


def test_restart_resets_to_first_frame(state):
    clock, st = state
    st.control_playback("4", "start", True)
    clock.at(7)
    assert shown(st, "4") == "P3"
    st.control_playback("4", "start", True)
    assert shown(st, "4") == "P1"


def test_snapshot_uses_playback_frames_per_zone(tmp_path, monkeypatch):
    path = write_bundle(tmp_path, bundle_data())
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(path))
    get_settings.cache_clear()
    with TestClient(app) as c:
        post = lambda body: c.post("/demo/api/admin/playback", json=body, headers=AUTH)  # noqa: E731
        assert post({"zoneId": "4", "action": "start"}).json()["sceneId"] == "P1"
        assert post({"zoneId": "9", "action": "start", "loop": False}).status_code == 200
        zones = {
            z["zoneId"]: z for z in c.get("/demo/api/admin/zones", headers=AUTH).json()["zones"]
        }
        assert zones["4"]["assessment"] == "RIP_SUSPECTED"
        assert zones["9"]["assessment"] == "REVIEW_FIRST"
        assert zones["5"]["assessment"] is None
        detail = c.get("/demo/api/admin/zones/9", headers=AUTH).json()
        assert detail["scene"]["sceneId"] == "Q1"
        listing = c.get("/demo/api/admin/playback", headers=AUTH).json()["playbacks"]
        assert [(p["zoneId"], p["running"], p["frames"]) for p in listing] == [
            ("4", True, 3),
            ("9", True, 3),
        ]
        assert post({"zoneId": "4", "action": "stop"}).json()["running"] is False
        # 인증·검증
        assert c.get("/demo/api/admin/playback").status_code == 401
        assert (
            c.post("/demo/api/admin/playback", json={"zoneId": "4", "action": "stop"}).status_code
            == 401
        )
        assert post({"zoneId": "7", "action": "start"}).status_code == 404
        for bad in (
            {"zoneId": "4", "action": "pause"},
            {"zoneId": 4, "action": "start"},
            {"zoneId": "4", "action": "start", "loop": "yes"},
            {"zoneId": "4", "action": "start", "x": 1},
            {},
        ):
            assert post(bad).status_code == 422, bad
    get_settings.cache_clear()


def test_ticker_style_sync_creates_request_without_reads(state):
    clock, st = state
    st.control_playback("4", "start", True)
    clock.at(3)
    st.sync_playback()  # 틱만 호출(읽기 없음)
    assert len(st.requests.all()) == 1


def test_bundle_without_playbacks_behaves_as_before(tmp_path):
    data = bundle_data(playbacks=[])
    loaded, errors = validate_file(write_bundle(tmp_path, data))
    assert errors == [] and loaded.playbacks == {}
    st = RipeyeState(loaded)
    assert st.playback_status() == []
    assert st.zone_scene("4") is None


def test_invalid_playbacks_report_all_violations(tmp_path):
    bad = [
        {"zoneId": "4", "sceneIds": ["P1", "NOPE"]},
        {"zoneId": "4", "sceneIds": ["Q1"]},
        {"zoneId": "9", "sceneIds": ["Q1"]},
    ]
    loaded, errors = validate_file(write_bundle(tmp_path, bundle_data(bad)))
    assert loaded is None
    text = "\n".join(errors)
    assert "unknown sceneId NOPE" in text
    assert "duplicate playback for zone 4" in text
    assert "Q1 belongs to zone 9, not 4" in text
    assert len(errors) == 3


def test_fixture_bundle_has_demo_playbacks_and_dwell():
    loaded, errors = validate_file(FIXTURE_BUNDLE)
    assert errors == [] and set(loaded.playbacks) == {"A", "B"}
    assert loaded.playbacks["A"].intervalSeconds == 3
    assert loaded.scenes["S02"].people.detections[0].dwellSeconds == 4.2


def test_no_bundle_playback_is_safe():
    st = RipeyeState(None)
    assert st.playback_status() == []
    with pytest.raises(Exception) as e:
        st.control_playback("4", "start", True)
    assert getattr(e.value, "status_code", None) == 404
