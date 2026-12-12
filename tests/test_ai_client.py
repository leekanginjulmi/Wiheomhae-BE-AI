import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.ai_client import AiClient, AiUnavailable
from app.ripeye.mock_ai import app as mock_ai_app

AUTH = {"Authorization": "Bearer ai-test"}
GOOD = {
    "rip": {"source": "MODEL_OUTPUT", "detections": [{"bbox": [0.4, 0.3, 0.6, 0.7], "score": 0.9}]},
    "people": {
        "source": "MODEL_OUTPUT",
        "detections": [
            {"bbox": [0.49, 0.49, 0.51, 0.51], "score": 0.8, "inWater": True, "dwellSeconds": 5}
        ],
    },
}


def client_with(handler) -> AiClient:
    return AiClient("http://ai.test", "k", 1.0, transport=httpx.MockTransport(handler))


def analyze(c: AiClient):
    return c.analyze(b"\xff\xd8img", "s02.png", "S02", "CAM")


def test_analyze_parses_and_sends_multipart_with_key():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["ctype"] = req.headers["content-type"]
        seen["body"] = req.read()
        return httpx.Response(200, json=GOOD)

    rip, people = analyze(client_with(handler))
    assert seen["auth"] == "Bearer k" and seen["ctype"].startswith("multipart/form-data")
    assert b'name="sceneId"' in seen["body"] and b"S02" in seen["body"]
    assert rip.detections[0].bbox == [0.4, 0.3, 0.6, 0.7]
    assert people.detections[0].dwellSeconds == 5


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(500, text="boom"),
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json={"rip": GOOD["rip"]}),  # people 누락
        lambda r: httpx.Response(
            200,
            json={
                **GOOD,
                "rip": {"source": "MODEL_OUTPUT", "detections": [{"bbox": [0.6, 0.3, 0.4, 0.7]}]},
            },
        ),
        lambda r: httpx.Response(
            200,
            json={
                **GOOD,
                "people": {"source": "UNAVAILABLE", "detections": GOOD["people"]["detections"]},
            },
        ),
        lambda r: httpx.Response(200, json=[1, 2]),
    ],
)
def test_bad_responses_become_ai_unavailable(handler):
    with pytest.raises(AiUnavailable):
        analyze(client_with(handler))


def test_timeout_and_connection_errors_become_ai_unavailable():
    def boom(req):
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(AiUnavailable, match="ConnectTimeout"):
        analyze(client_with(boom))
    with pytest.raises(AiUnavailable):
        client_with(boom).health()
    with pytest.raises(AiUnavailable, match="503"):
        client_with(lambda r: httpx.Response(503)).health()
    assert client_with(lambda r: httpx.Response(200, json={"status": "ok"})).health() >= 0


# ── 서버 통합: 모의 AI 서버를 실제로 띄운다 ──────────────────────────
def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def mock_ai():
    port = _port()
    srv = uvicorn.Server(
        uvicorn.Config(mock_ai_app, host="127.0.0.1", port=port, log_level="error")
    )
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(timeout=5)


def make_client(monkeypatch, ai_url):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "ai-test")
    monkeypatch.delenv("RIPEYE_BUNDLE_PATH", raising=False)
    if ai_url:
        monkeypatch.setenv("RIPEYE_AI_BASE_URL", ai_url)
    else:
        monkeypatch.delenv("RIPEYE_AI_BASE_URL", raising=False)
    get_settings.cache_clear()
    return TestClient(app)


def test_not_configured(monkeypatch):
    with make_client(monkeypatch, None) as c:
        assert c.get("/demo/api/admin/ai/health", headers=AUTH).json() == {
            "configured": False,
            "reachable": False,
            "latencyMs": None,
        }
        c.post("/demo/api/admin/scene", json={"sceneId": "S02"}, headers=AUTH)
        r = c.post("/demo/api/admin/scene/analyze", headers=AUTH)
        assert r.status_code == 503 and r.json()["error"] == "AI_NOT_CONFIGURED"
    get_settings.cache_clear()


def test_analyze_requires_admin_and_a_selected_scene(monkeypatch, mock_ai):
    with make_client(monkeypatch, mock_ai) as c:
        assert c.post("/demo/api/admin/scene/analyze").status_code == 401
        r = c.post("/demo/api/admin/scene/analyze", headers=AUTH)
        assert r.status_code == 409 and r.json()["error"] == "NO_SCENE_SELECTED"
    get_settings.cache_clear()


def test_analyze_with_live_mock_ai_updates_scene_and_creates_request(monkeypatch, mock_ai):
    with make_client(monkeypatch, mock_ai) as c:
        h = c.get("/demo/api/admin/ai/health", headers=AUTH).json()
        assert h["configured"] and h["reachable"] and h["latencyMs"] < 500
        # 모의 AI는 번들의 sceneId 결과를 그대로 돌려준다.
        c.post("/demo/api/admin/scene", json={"sceneId": "S02"}, headers=AUTH)
        r = c.post("/demo/api/admin/scene/analyze", headers=AUTH)
        assert r.status_code == 200
        scene = r.json()["scene"]
        assert scene["sceneId"] == "S02" and scene["assessment"] == "REVIEW_FIRST"
        assert r.headers["cache-control"] == "no-store"
        # 서버 상태에도 반영: 요청이 생겼고 현재 장면이 유지된다
        assert (
            c.get("/demo/api/admin/scene", headers=AUTH).json()["scene"]["assessment"]
            == "REVIEW_FIRST"
        )
        reqs = c.get("/demo/api/admin/requests", headers=AUTH).json()
        assert json.dumps(reqs).count("person_in_rip") >= 1
    get_settings.cache_clear()


def test_ai_failure_keeps_scene_unchanged(monkeypatch):
    dead = f"http://127.0.0.1:{_port()}"  # 아무도 듣지 않는 포트
    with make_client(monkeypatch, dead) as c:
        assert c.get("/demo/api/admin/ai/health", headers=AUTH).json()["reachable"] is False
        c.post("/demo/api/admin/scene", json={"sceneId": "S01"}, headers=AUTH)
        before = c.get("/demo/api/admin/scene", headers=AUTH).json()
        r = c.post("/demo/api/admin/scene/analyze", headers=AUTH)
        assert r.status_code == 502 and r.json()["error"] == "AI_UNAVAILABLE"
        assert c.get("/demo/api/admin/scene", headers=AUTH).json() == before
    get_settings.cache_clear()


def test_live_result_replaces_unassessable_and_creates_request(monkeypatch):
    """S04는 번들에서 UNASSESSABLE. AI가 박스 안 입수객을 주면 REVIEW_FIRST로 다시 계산된다."""
    with make_client(monkeypatch, "http://ai.test") as c:
        c.app.state.ai_client = client_with(lambda r: httpx.Response(200, json=GOOD))
        c.post("/demo/api/admin/scene", json={"sceneId": "S04"}, headers=AUTH)
        assert c.get("/demo/api/admin/scene", headers=AUTH).json()["scene"]["assessment"] == (
            "UNASSESSABLE"
        )
        r = c.post("/demo/api/admin/scene/analyze", headers=AUTH)
        assert r.status_code == 200 and r.json()["scene"]["assessment"] == "REVIEW_FIRST"
        # S04의 구역은 "B"(번들이 아직 A/B)라서 15구역 스냅샷에는 나타나지 않고 요청 목록에만 있다
        listed = c.get("/demo/api/admin/requests", headers=AUTH).json()
        assert json.dumps(listed, separators=(",", ":")).count('"zoneId":"B"') == 1
    get_settings.cache_clear()
