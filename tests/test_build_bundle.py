import copy
import json

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.build_bundle import main

RIP_BOX = {"bbox": [0.4, 0.3, 0.6, 0.7], "score": 0.8}


def frame(sid, **kw):
    base = {
        "sceneId": sid,
        "cameraId": "CAM1",
        "capturedAt": None,
        "groupId": f"g-{sid}",
        "relativeImagePath": f"img/{sid.lower()}.jpg",
        "frameWidth": 1920,
        "frameHeight": 1080,
        "split": "DEMO",
        "zoneId": "A",
    }
    base.update(kw)
    return base


MANIFEST = {"schemaVersion": 1, "frames": [frame(f"S0{i}") for i in range(1, 5)]}
RIP = {
    "schemaVersion": 1,
    "results": [
        {"sceneId": s, "cameraId": "CAM1", "source": "MODEL_OUTPUT", "detections": [RIP_BOX]}
        for s in ("S01", "S02", "S03")
    ],  # S04는 결과 없음
}
PEOPLE = {
    "schemaVersion": 1,
    "results": [
        {
            "sceneId": "S01",
            "cameraId": "CAM1",
            "source": "SIMULATED",
            "detections": [{"bbox": [0.1, 0.8, 0.15, 0.9], "score": None, "inWater": False}],
        },
        {
            "sceneId": "S02",
            "cameraId": "CAM1",
            "source": "SIMULATED",
            "detections": [{"bbox": [0.49, 0.49, 0.51, 0.51], "score": None, "inWater": True}],
        },
        {"sceneId": "S03", "cameraId": "CAM1", "source": "SIMULATED", "detections": []},
    ],
}


@pytest.fixture
def work(tmp_path):
    (tmp_path / "img").mkdir()
    for i in range(1, 6):
        (tmp_path / "img" / f"s0{i}.jpg").write_bytes(b"\xff\xd8fakejpeg" + bytes([i]))

    def write(manifest=MANIFEST, rip=RIP, people=PEOPLE):
        for name, data in (("manifest", manifest), ("rip", rip), ("people", people)):
            (tmp_path / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
        return [
            "--manifest", str(tmp_path / "manifest.json"),
            "--rip", str(tmp_path / "rip.json"),
            "--people", str(tmp_path / "people.json"),
            "--out", str(tmp_path / "out"),
        ]  # fmt: skip

    return tmp_path, write


def test_builds_valid_bundle(work, capsys):
    tmp, write = work
    assert main(write()) == 0
    out = capsys.readouterr().out
    assert "BUILT" in out and "4 scenes, 4 images" in out
    bundle = json.loads((tmp / "out" / "bundle.v1.json").read_text(encoding="utf-8"))
    by = {s["sceneId"]: s for s in bundle["scenes"]}
    assert by["S01"]["assessment"] == "RIP_SUSPECTED"
    assert by["S02"]["assessment"] == "REVIEW_FIRST"
    assert by["S03"]["assessment"] == "RIP_SUSPECTED"
    assert by["S04"]["assessment"] == "UNASSESSABLE"  # 결과 누락
    assert by["S04"]["rip"] == {"source": "UNAVAILABLE", "detections": []}
    assert by["S01"]["inputMode"] == "ARCHIVE" and by["S04"]["inputMode"] == "SIMULATED"
    assert by["S01"]["mediaPath"] == "s01.jpg"
    assert sorted(p.name for p in (tmp / "out" / "assets").iterdir()) == [
        "s01.jpg", "s02.jpg", "s03.jpg", "s04.jpg",
    ]  # fmt: skip
    assert "입력 모드: 혼합" in out


def mutate(manifest=None, rip=None, people=None):
    m, r, p = (copy.deepcopy(x) for x in (MANIFEST, RIP, PEOPLE))
    if manifest:
        manifest(m)
    if rip:
        rip(r)
    if people:
        people(p)
    return m, r, p


def _camera(r):
    r["results"][0]["cameraId"] = "OTHER"


def _no_image(m):
    m["frames"][0]["relativeImagePath"] = "img/absent.jpg"


def _escape(m):
    m["frames"][0]["relativeImagePath"] = "../outside.jpg"


def _bbox(r):
    r["results"][0]["detections"][0]["bbox"] = [0.5, 0.2, 0.4, 0.9]


def _dup(m):
    m["frames"][1]["sceneId"] = "S01"


def _nozone(m):
    del m["frames"][0]["zoneId"]


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"rip": _camera}, "cameraId OTHER != manifest CAM1"),
        ({"manifest": _no_image}, "image not found"),
        ({"manifest": _escape}, "escapes the manifest folder"),
        ({"rip": _bbox}, "bbox"),
        ({"manifest": _dup}, "duplicate sceneId S01"),
        ({"manifest": _nozone}, "zoneId missing"),
    ],
)
def test_bad_inputs_fail_with_exit_1_and_write_nothing(work, capsys, kwargs, needle):
    tmp, write = work
    (tmp.parent / "outside.jpg").write_bytes(b"x")
    assert main(write(*mutate(**kwargs))) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL build") and needle in out
    assert not (tmp / "out").exists()


def test_zone_map_fills_missing_zone(work):
    tmp, write = work
    args = write(*mutate(manifest=_nozone))
    assert main(args + ["--zone-map", "S01=B"]) == 0
    bundle = json.loads((tmp / "out" / "bundle.v1.json").read_text(encoding="utf-8"))
    assert {s["sceneId"]: s["zoneId"] for s in bundle["scenes"]}["S01"] == "B"


def test_split_filter_and_all_splits(work):
    tmp, write = work

    def add_train(m):
        m["frames"].append(frame("S05", split="TRAIN"))

    args = write(*mutate(manifest=add_train))
    assert main(args) == 0
    ids = [s["sceneId"] for s in json.loads((tmp / "out/bundle.v1.json").read_text())["scenes"]]
    assert ids == ["S01", "S02", "S03", "S04"]
    assert main(args + ["--all-splits"]) == 0
    ids = [s["sceneId"] for s in json.loads((tmp / "out/bundle.v1.json").read_text())["scenes"]]
    assert ids == ["S01", "S02", "S03", "S04", "S05"]


def test_unknown_and_duplicate_results_are_reported(work, capsys):
    tmp, write = work

    def extra(r):
        r["results"].append({**r["results"][0], "sceneId": "S99"})
        r["results"].append(copy.deepcopy(r["results"][0]))

    assert main(write(*mutate(rip=extra))) == 1
    out = capsys.readouterr().out
    assert "unknown sceneId S99" in out and "duplicate result for sceneId S01" in out


def test_bad_json_and_missing_files(work, capsys):
    tmp, write = work
    args = write()
    (tmp / "rip.json").write_text("{nope")
    assert main(args) == 1
    assert "rip: invalid JSON" in capsys.readouterr().out
    (tmp / "people.json").unlink()
    assert main(args) == 1
    assert "people: cannot read" in capsys.readouterr().out


def test_image_name_collision(work, capsys):
    tmp, write = work
    (tmp / "img2").mkdir()
    (tmp / "img2" / "s01.jpg").write_bytes(b"other")

    def clash(m):
        m["frames"][1]["relativeImagePath"] = "img2/s01.jpg"

    assert main(write(*mutate(manifest=clash))) == 1
    assert "filename collision" in capsys.readouterr().out


def test_server_reads_built_bundle(work, monkeypatch):
    tmp, write = work
    assert main(write()) == 0
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "t")
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(tmp / "out" / "bundle.v1.json"))
    get_settings.cache_clear()
    auth = {"Authorization": "Bearer t"}
    with TestClient(app) as c:
        res = c.post("/demo/api/admin/scene", json={"sceneId": "S02"}, headers=auth)
        assert res.status_code == 200 and res.json()["scene"]["assessment"] == "REVIEW_FIRST"
        media = c.get("/demo/api/admin/media/s02.jpg", headers=auth)
        assert media.status_code == 200 and media.content.startswith(b"\xff\xd8fakejpeg")
    get_settings.cache_clear()


def _times(m, stamps):
    for f, t in zip(m["frames"], stamps, strict=True):
        f["capturedAt"] = t


def test_playbacks_sorted_by_captured_at(work, capsys):
    tmp, write = work
    m, r, p = mutate(
        manifest=lambda m: _times(
            m,
            [
                "2026-07-01T10:00:09+09:00",
                "2026-07-01T10:00:00+09:00",
                None,
                "2026-07-01T00:30:00Z",  # UTC 00:30 = KST 09:30, 가장 이른 시각
            ],
        )
    )
    assert main(write(m, r, p)) == 0
    assert "PLAYBACKS 1 zones" in capsys.readouterr().out
    bundle = json.loads((tmp / "out" / "bundle.v1.json").read_text(encoding="utf-8"))
    assert bundle["playbacks"] == [
        {"zoneId": "A", "intervalSeconds": 3.0, "sceneIds": ["S04", "S02", "S01", "S03"]}
    ]  # 날짜 있는 것 시각순, 없는 S03은 뒤


def test_playbacks_per_zone_skip_single_and_options(work):
    tmp, write = work

    def zones(m):
        m["frames"][2]["zoneId"] = "7"
        m["frames"][3]["zoneId"] = "7"
        m["frames"][2]["capturedAt"] = "2026-07-01T10:00:05+09:00"
        m["frames"][3]["capturedAt"] = "2026-07-01T10:00:01+09:00"
        m["frames"][1]["zoneId"] = "9"  # 장면 1개뿐인 구역 → 만들지 않음

    m, r, p = mutate(manifest=zones)
    args = write(m, r, p)
    assert main([*args, "--interval", "2.5"]) == 0
    got = json.loads((tmp / "out" / "bundle.v1.json").read_text(encoding="utf-8"))
    pbs = {x["zoneId"]: x for x in got["playbacks"]}
    assert set(pbs) == {"7"}
    assert pbs["7"] == {"zoneId": "7", "intervalSeconds": 2.5, "sceneIds": ["S04", "S03"]}
    assert main([*args, "--no-playbacks"]) == 0
    got = json.loads((tmp / "out" / "bundle.v1.json").read_text(encoding="utf-8"))
    assert "playbacks" not in got


def test_playbacks_bad_inputs(work, capsys):
    _, write = work
    m, r, p = mutate(manifest=lambda m: m["frames"][0].update(capturedAt="어제"))
    assert main(write(m, r, p)) == 1
    assert "capturedAt is not ISO 8601: 어제" in capsys.readouterr().out
    assert main([*write(), "--interval", "0"]) == 1
    assert "interval must be > 0" in capsys.readouterr().out
