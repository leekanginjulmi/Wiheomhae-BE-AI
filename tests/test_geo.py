import json
import logging
import shutil

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.bundle import FIXTURE_BUNDLE, validate_file
from app.ripeye.geo import Homography, load_calibration

TOKEN = "geo-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
TOL = 1e-6

SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
TILTED = [(0.1, 0.9), (0.9, 0.95), (0.7, 0.3), (0.25, 0.35)]  # 원근으로 기울어진 사각형
MAP_M = [(0.0, 0.0), (60.0, 0.0), (60.0, 80.0), (0.0, 80.0)]
MAP_LL = [(129.1585, 35.1580), (129.1600, 35.1580), (129.1600, 35.1590), (129.1585, 35.1590)]


@pytest.mark.parametrize(
    ("image", "target"),
    [(SQUARE, MAP_M), (TILTED, MAP_M), (TILTED, MAP_LL), (SQUARE, MAP_LL)],
)
def test_reference_points_reproduce_map_points_within_1e6(image, target):
    h = Homography(image, target)
    for (x, y), (u, v) in zip(image, target, strict=True):
        got = h.project(x, y)
        assert got is not None
        assert abs(got[0] - u) < TOL and abs(got[1] - v) < TOL


def test_interior_points_are_proportional_for_square_to_rectangle():
    h = Homography(SQUARE, MAP_M)  # 정사각형 → 60×80 직사각형(아핀)
    for x, y in [(0.5, 0.5), (0.25, 0.75), (0.1, 0.9)]:
        u, v = h.project(x, y)
        assert abs(u - 60 * x) < TOL and abs(v - 80 * y) < TOL


def test_perspective_center_of_tilted_quad_is_inside_map_quad():
    h = Homography(TILTED, MAP_M)
    u, v = h.project(0.5, 0.6)
    assert 0 < u < 60 and 0 < v < 80
    # 사다리꼴 위쪽(먼 곳)이 압축되므로 영상 중심은 지도 중심(30, 40)이 아니다
    assert abs(v - 40) > 1


@pytest.mark.parametrize(
    "image",
    [
        [(0.1, 0.1), (0.2, 0.2), (0.3, 0.3), (0.9, 0.1)],  # 세 점이 일직선
        [(0.1, 0.1), (0.1, 0.1), (0.9, 0.9), (0.1, 0.9)],  # 중복 점
        [(0.0, 0.5), (0.3, 0.5), (0.6, 0.5), (1.0, 0.5)],  # 전부 일직선
    ],
)
def test_degenerate_points_rejected(image):
    with pytest.raises(ValueError):
        Homography(image, MAP_M)
    with pytest.raises(ValueError):
        Homography(SQUARE, image)


def test_wrong_point_count_rejected():
    with pytest.raises(ValueError):
        Homography(SQUARE[:3], MAP_M[:3])


def test_denominator_nonpositive_returns_none_without_error():
    h = Homography(SQUARE, MAP_M)
    h.h = [1, 0, 0, 0, 1, 0, -5, 0]  # 분모 1 - 5x: x가 0.2 이상이면 0 이하(수평선 너머)
    assert h.project(0.1, 0.5) is not None
    assert h.project(0.2, 0.5) is None
    assert h.project(0.9, 0.5) is None
    assert h.project(float("inf"), 0.0) is None  # 비유한 입력도 예외 없이 None


def test_small_scale_map_coordinates_are_not_mistaken_for_collinear():
    h = Homography(SQUARE, MAP_LL)  # 위·경도 값 범위가 0.001 수준
    u, v = h.project(0.5, 0.5)
    assert abs(u - 129.15925) < 1e-9 and abs(v - 35.1585) < 1e-9


def test_nearly_collinear_points_rejected_at_any_scale():
    nearly = [(0.0, 0.0), (0.5, 0.0004), (1.0, 0.0), (0.0, 1.0)]
    with pytest.raises(ValueError):
        Homography(nearly, MAP_M)
    scaled = [(x * 1000, y * 1000) for x, y in nearly]  # 규모를 키워도 같은 판정
    with pytest.raises(ValueError):
        Homography(SQUARE, scaled)


def write_calibration(tmp_path, zones):
    path = tmp_path / "cal.json"
    path.write_text(json.dumps({"schemaVersion": 1, "zones": zones}), encoding="utf-8")
    return str(path)


def cal_zone(image=TILTED, target=MAP_M, unit="m"):
    return {"unit": unit, "image": [list(p) for p in image], "map": [list(p) for p in target]}


def test_bad_zone_is_skipped_others_load_and_all_violations_logged(tmp_path, caplog):
    zones = {
        "3": cal_zone(),
        "5": cal_zone(image=[(0.1, 0.1), (0.2, 0.2), (0.3, 0.3), (0.9, 0.1)]),  # 일직선
        "6": {"unit": "m", "image": [[0, 0]] * 3, "map": [[0, 0]] * 4},  # 점 개수
        "7": cal_zone(image=[(0.0, 0.0), (1.5, 0.0), (1.0, 1.0), (0.0, 1.0)]),  # 범위 밖
        "99": cal_zone(),  # 없는 구역
        "8": {"unit": "m", "image": SQUARE, "map": MAP_M, "extra": 1},  # 알 수 없는 키
    }
    with caplog.at_level(logging.ERROR, logger="ripeye.geo"):
        cal = load_calibration(write_calibration(tmp_path, zones))
    assert list(cal.zones) == ["3"]
    assert "5 zone(s) skipped" in caplog.text
    for z in ("5:", "6:", "7:", "99:", "8:"):
        assert z in caplog.text


@pytest.mark.parametrize("content", ["not json", '{"schemaVersion": 2, "zones": {}}', "[]"])
def test_unreadable_or_invalid_file_disables_mapping(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    assert load_calibration(str(path)).zones == {}
    assert load_calibration(str(tmp_path / "missing.json")).zones == {}
    assert load_calibration(None).zones == {}


def make_bundle(tmp_path):
    shutil.copytree(FIXTURE_BUNDLE.parent, tmp_path / "b")
    path = tmp_path / "b" / "bundle.v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("playbacks", None)  # 장면을 다른 구역으로 옮기므로 재생 목록은 뺀다
    for s in data["scenes"]:  # S01·S02를 구역 5, S03을 구역 6으로
        s["zoneId"] = {"S01": "5", "S02": "5", "S03": "6", "S04": "6"}[s["sceneId"]]
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded, errors = validate_file(path)
    assert errors == []
    return path, loaded


@pytest.fixture
def client(tmp_path, monkeypatch):
    path, _ = make_bundle(tmp_path)
    cal = write_calibration(tmp_path, {"5": cal_zone()})
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", "r")
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(path))
    monkeypatch.setenv("RIPEYE_CALIBRATION_PATH", cal)
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def pick(client, sid):
    return client.post("/demo/api/admin/scene", json={"sceneId": sid}, headers=AUTH)


def test_detail_has_map_view_with_matching_counts(client):
    pick(client, "S02")
    detail = client.get("/demo/api/admin/zones/5", headers=AUTH).json()
    scene = detail["scene"]
    mv = detail["mapView"]
    assert mv["unit"] == "m"
    assert len(mv["people"]) == len(scene["people"]["detections"]) >= 1
    assert len(mv["rip"]) == len(scene["rip"]["detections"]) >= 1
    assert all(len(r) == 4 for r in mv["rip"])
    # 발 위치 = 박스 하단 중앙
    x1, y1, x2, y2 = scene["people"]["detections"][0]["bbox"]
    h = Homography(TILTED, MAP_M)
    ex, ey = h.project((x1 + x2) / 2, y2)
    assert abs(mv["people"][0]["x"] - ex) < 1e-6 and abs(mv["people"][0]["y"] - ey) < 1e-6


def test_uncalibrated_or_empty_zone_has_null_map_view(client):
    pick(client, "S03")  # 구역 6: 보정 없음
    assert client.get("/demo/api/admin/zones/6", headers=AUTH).json()["mapView"] is None
    # 보정은 있지만 장면이 없는 구역
    pick(client, "S03")
    assert client.get("/demo/api/admin/zones/5", headers=AUTH).json()["mapView"] is None


def test_calibration_endpoint_and_auth(client):
    assert client.get("/demo/api/admin/calibration", headers=AUTH).json() == {
        "zones": [{"zoneId": "5", "unit": "m"}]
    }
    assert client.get("/demo/api/admin/calibration").status_code == 401
    responder = {"Authorization": "Bearer r", "X-Responder-Id": "Z05-L"}
    assert client.get("/demo/api/admin/calibration", headers=responder).status_code == 401


def test_server_without_calibration_file_is_unchanged(tmp_path, monkeypatch):
    path, _ = make_bundle(tmp_path)
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(path))
    monkeypatch.delenv("RIPEYE_CALIBRATION_PATH", raising=False)
    get_settings.cache_clear()
    with TestClient(app) as c:
        pick(c, "S02")
        detail = c.get("/demo/api/admin/zones/5", headers=AUTH).json()
        assert detail["mapView"] is None and detail["scene"]["sceneId"] == "S02"
        assert c.get("/demo/api/admin/calibration", headers=AUTH).json() == {"zones": []}
        assert c.get("/demo/health").status_code == 200
    get_settings.cache_clear()


def test_example_calibration_file_is_valid():
    cal = load_calibration("fixtures/calibration.example.json")
    assert cal.has("5")
    u, v = cal.zones["5"].homography.project(0.05, 0.95)
    assert abs(u) < TOL and abs(v) < TOL
