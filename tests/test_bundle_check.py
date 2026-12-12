import copy
import json
import logging
import shutil
from pathlib import Path

import pytest

from app.ripeye.bundle import FIXTURE_BUNDLE, load_bundle
from app.ripeye.check_bundle import main

BASE = json.loads(FIXTURE_BUNDLE.read_text(encoding="utf-8"))


@pytest.fixture
def make(tmp_path):
    """번들 dict를 수정해 tmp_path에 쓰고 경로를 돌려준다. assets/는 fixtures 것을 복사."""
    shutil.copytree(FIXTURE_BUNDLE.parent / "assets", tmp_path / "assets")

    def _make(mutate=None) -> Path:
        data = copy.deepcopy(BASE)
        if mutate:
            mutate(data)
        path = tmp_path / "bundle.v1.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    return _make


def test_fixture_bundle_passes(capsys):
    assert main([str(FIXTURE_BUNDLE)]) == 0
    out = capsys.readouterr().out
    assert "OK" in out and "4 scenes, 4 images" in out
    assert "S02 zone=A assessment=REVIEW_FIRST rip=1 people=1" in out


def test_valid_copy_passes(make, capsys):
    assert main([str(make())]) == 0


def _schema(d):
    d["schemaVersion"] = 2


def _zone(d):
    d["scenes"][0]["zoneId"] = "C"


def _dup(d):
    d["scenes"][1]["sceneId"] = "S01"


def _bbox(d):
    d["scenes"][0]["rip"]["detections"][0]["bbox"] = [0.5, 0.2, 0.4, 0.9]


def _score(d):
    d["scenes"][0]["rip"]["detections"][0]["score"] = 1.5


def _unavailable(d):
    d["scenes"][0]["rip"]["source"] = "UNAVAILABLE"


def _escape(d):
    d["scenes"][0]["mediaPath"] = "../bundle.v1.json"


def _missing(d):
    d["scenes"][0]["mediaPath"] = "nope.png"


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (_schema, "schemaVersion"),
        (_zone, "zoneId"),
        (_dup, "sceneId must be unique"),
        (_bbox, "bbox"),
        (_score, "score"),
        (_unavailable, "UNAVAILABLE requires empty detections"),
        (_escape, "mediaPath"),
        (_missing, "file not found"),
    ],
)
def test_each_violation_fails_with_exit_1(make, capsys, mutate, needle):
    assert main([str(make(mutate))]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL") and needle in out


def test_all_violations_reported_at_once(make, capsys):
    def three(d):
        _zone(d)
        _score(d)
        _missing(d)

    assert main([str(make(three))]) == 1
    out = capsys.readouterr().out
    assert "3 violations" in out
    assert out.count("\n  - ") == 3


def test_unreadable_inputs(tmp_path, capsys):
    assert main([str(tmp_path / "absent.json")]) == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert main([str(bad)]) == 1
    assert main([]) == 2
    assert main(["a", "b"]) == 2


def test_server_falls_back_and_logs_each_violation(make, caplog):
    def two(d):
        _zone(d)
        _score(d)

    with caplog.at_level(logging.ERROR, logger="ripeye.bundle"):
        loaded = load_bundle(str(make(two)))
    assert loaded is not None and set(loaded.scenes) == {"S01", "S02", "S03", "S04"}
    text = caplog.text
    assert "2 violations" in text and "zoneId" in text and "score" in text
    assert "using fixture bundle" in text


def test_load_bundle_returns_none_when_nothing_loads(monkeypatch, tmp_path):
    monkeypatch.setattr("app.ripeye.bundle.FIXTURE_BUNDLE", tmp_path / "gone.json")
    assert load_bundle(None) is None


def _wrong_assessment(d):
    d["scenes"][1]["assessment"] = "NO_SIGNAL"  # S02는 REVIEW_FIRST여야 한다


def test_assessment_mismatch_fails_check_and_falls_back(make, capsys, caplog):
    path = make(_wrong_assessment)
    assert main([str(path)]) == 1
    out = capsys.readouterr().out
    assert "assessment" in out and "imply REVIEW_FIRST" in out and "S02" in out
    with caplog.at_level(logging.ERROR, logger="ripeye.bundle"):
        loaded = load_bundle(str(path))
    assert loaded.scenes["S02"].assessment == "REVIEW_FIRST"  # 모의 번들로 대체
    assert "S02" in caplog.text and "imply REVIEW_FIRST" in caplog.text


def test_check_prints_input_mode_summary(capsys):
    assert main([str(FIXTURE_BUNDLE)]) == 0
    out = capsys.readouterr().out
    assert (
        "입력 모드: 전체 모의 | rip SIMULATED=3 UNAVAILABLE=1 | people SIMULATED=3 UNAVAILABLE=1"
        in out
    )


def test_mixed_mode_summary(make, capsys):
    def mixed(d):
        for sc in d["scenes"]:
            if sc["rip"]["source"] == "SIMULATED":
                sc["rip"]["source"] = "MODEL_OUTPUT"

    assert main([str(make(mixed))]) == 0
    assert "입력 모드: 혼합" in capsys.readouterr().out
