import json
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import get_settings
from app.main import app
from app.ripeye.build_bundle import Frame, Manifest, assemble


@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    frames = [
        Frame(
            sceneId=scene_id,
            cameraId="CAM7",
            capturedAt=captured_at,
            groupId="G7",
            relativeImagePath=f"{scene_id}.png",
            frameWidth=200,
            frameHeight=100,
            split="DEMO",
            zoneId="7",
        )
        for scene_id, captured_at in [
            ("candidate", "2019-06-07T09:02:48+09:00"),
            ("empty", "2019-06-07T09:02:51+09:00"),
            ("unavailable", "2019-06-07T09:02:54+09:00"),
        ]
    ]
    for index, frame in enumerate(frames):
        Image.new("RGB", (200, 100), (index * 60, 30, 60)).save(tmp_path / frame.relativeImagePath)
    path = tmp_path / "manifest.v1.json"
    path.write_text(Manifest(schemaVersion=1, frames=frames).model_dump_json(), encoding="utf-8")
    return path


def _export(manifest: Path, index: Path, output: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ai.water_person.export_people",
            "--manifest",
            str(manifest),
            "--index",
            str(index),
            "--out",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


@pytest.fixture
def replay_bundle(tmp_path: Path, manifest_path: Path) -> Path:
    prediction_dir = tmp_path / "predictions"
    prediction_dir.mkdir()
    candidate = {"bbox": [80, 40, 120, 60], "score": 0.87}
    for scene_id, detections in [("candidate", [candidate]), ("empty", [])]:
        (prediction_dir / f"{scene_id}.json").write_text(
            json.dumps({"width": 200, "height": 100, "detections": detections}), encoding="utf-8"
        )
    index = prediction_dir / "index.json"
    index.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "results": [
                    {"sceneId": "candidate", "cameraId": "CAM7", "resultPath": "candidate.json"},
                    {"sceneId": "empty", "cameraId": "CAM7", "resultPath": "empty.json"},
                    {"sceneId": "unavailable", "cameraId": "CAM7", "resultPath": None},
                ],
            }
        ),
        encoding="utf-8",
    )
    rip = tmp_path / "rip-results.v1.json"
    rip.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "results": [
                    {
                        "sceneId": scene_id,
                        "cameraId": "CAM7",
                        "source": "SIMULATED",
                        "detections": [{"bbox": [0.3, 0.3, 0.7, 0.7]}],
                    }
                    for scene_id in ("candidate", "empty", "unavailable")
                ],
            }
        ),
        encoding="utf-8",
    )
    people = tmp_path / "people-results.v1.json"

    exported = _export(manifest_path, index, people)
    assert exported.returncode == 0, exported.stderr
    assert assemble(manifest_path, rip, people, tmp_path / "bundle")[1] == []
    return tmp_path / "bundle" / "bundle.v1.json"


@pytest.fixture
def replay_client(replay_bundle: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("RIPEYE_BUNDLE_PATH", str(replay_bundle))
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "ai2-replay-test")
    get_settings.cache_clear()
    try:
        with TestClient(app, headers={"Authorization": "Bearer ai2-replay-test"}) as client:
            yield client
    finally:
        get_settings.cache_clear()


@dataclass(frozen=True, slots=True)
class ExpectedReplay:
    scene_id: str
    captured_at: str
    source: str
    assessment: str
    people: int


@pytest.mark.parametrize(
    "expected",
    [
        ExpectedReplay("candidate", "2019-06-07T09:02:48+09:00", "MODEL_OUTPUT", "REVIEW_FIRST", 1),
        ExpectedReplay("empty", "2019-06-07T09:02:51+09:00", "MODEL_OUTPUT", "RIP_SUSPECTED", 0),
        ExpectedReplay(
            "unavailable", "2019-06-07T09:02:54+09:00", "UNAVAILABLE", "UNASSESSABLE", 0
        ),
    ],
    ids=["candidate", "zero-detections", "unavailable"],
)
def test_exported_scene_reaches_admin_snapshot_detail_and_media(
    replay_client: TestClient, replay_bundle: Path, expected: ExpectedReplay
) -> None:
    selected = replay_client.post("/demo/api/admin/scene", json={"sceneId": expected.scene_id})
    assert selected.status_code == 200, selected.text

    snapshot = replay_client.get("/demo/api/admin/zones")
    detail = replay_client.get("/demo/api/admin/zones/7")
    assert snapshot.status_code == detail.status_code == 200
    assert snapshot.json()["inputMode"] == "혼합"
    assert snapshot.json()["dataAt"] == expected.captured_at
    zone = next(item for item in snapshot.json()["zones"] if item["zoneId"] == "7")
    body = detail.json()
    assert zone["assessment"] == body["assessment"] == expected.assessment
    assert (
        zone["analysis"]
        == body["analysis"]
        == {
            "ripSource": "SIMULATED",
            "peopleSource": expected.source,
            "ripBoxes": 1,
            "people": expected.people,
            "peopleInRip": expected.people,
        }
    )
    assert zone["request"] is None
    scene = body["scene"]
    filename = f"{expected.scene_id}.png"
    assert (scene["sceneId"], scene["cameraId"], scene["zoneId"], scene["mediaPath"]) == (
        expected.scene_id,
        "CAM7",
        "7",
        filename,
    )
    detections = scene["people"]["detections"]
    assert len(detections) == expected.people
    if expected.people:
        assert detections == [
            {
                "bbox": [0.4, 0.4, 0.6, 0.6],
                "score": 0.87,
                "inWater": True,
                "dwellSeconds": None,
            }
        ]
    media = replay_client.get(f"/demo/api/admin/media/{filename}")
    assert media.status_code == 200
    assert media.content == (replay_bundle.parent / "assets" / filename).read_bytes()


@pytest.mark.parametrize(
    ("result_path", "diagnostic"),
    [
        ("invalid.json", "cannot read invalid.json"),
        ("../outside.json", "resultPath must be relative to the index folder"),
    ],
)
def test_invalid_inference_file_does_not_publish_results(
    tmp_path: Path, manifest_path: Path, result_path: str, diagnostic: str
) -> None:
    prediction_dir = tmp_path / "predictions"
    prediction_dir.mkdir()
    (prediction_dir / "invalid.json").write_text('{"detections":[]}', encoding="utf-8")
    index = prediction_dir / "index.json"
    index.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "results": [
                    {"sceneId": "candidate", "cameraId": "CAM7", "resultPath": result_path}
                ],
            }
        ),
        encoding="utf-8",
    )
    people = tmp_path / "people-results.v1.json"

    exported = _export(manifest_path, index, people)

    assert exported.returncode == 1
    assert diagnostic in exported.stderr
    assert not people.exists()
