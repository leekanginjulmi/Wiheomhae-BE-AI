import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from app.ripeye.build_bundle import Frame, Manifest, assemble
from app.ripeye.bundle import validate_file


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
    image = Image.new("RGB", (200, 100))
    for frame in frames:
        image.save(tmp_path / frame.relativeImagePath)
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


def test_export_is_consumed_by_backend_with_manifest_metadata(
    tmp_path: Path, manifest_path: Path
) -> None:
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
    loaded, errors = validate_file(tmp_path / "bundle" / "bundle.v1.json")

    assert loaded is not None, errors
    scene = loaded.scenes["candidate"]
    assert (scene.cameraId, scene.zoneId, scene.capturedAt) == (
        "CAM7",
        "7",
        "2019-06-07T09:02:48+09:00",
    )
    assert scene.assessment == "REVIEW_FIRST"
    assert scene.people.detections[0].model_dump() == {
        "bbox": [0.4, 0.4, 0.6, 0.6],
        "score": 0.87,
        "inWater": True,
        "dwellSeconds": None,
    }
    assert loaded.scenes["empty"].people.source == "MODEL_OUTPUT"
    assert loaded.scenes["empty"].assessment == "RIP_SUSPECTED"
    assert loaded.scenes["unavailable"].people.source == "UNAVAILABLE"
    assert loaded.scenes["unavailable"].assessment == "UNASSESSABLE"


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
