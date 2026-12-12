import pytest

from ai.water_person.model import Detection, InferenceResult
from ai.water_person.people_results import (
    PeopleResultsError,
    SceneInference,
    build_people_results,
)
from app.ripeye.build_bundle import Frame, Manifest


def _frame(scene_id: str) -> Frame:
    return Frame(
        sceneId=scene_id,
        cameraId="CAM1",
        groupId="group",
        relativeImagePath=f"{scene_id}.jpg",
        frameWidth=200,
        frameHeight=100,
        split="DEMO",
    )


def test_exports_normalized_boxes_and_distinguishes_empty_from_unavailable() -> None:
    manifest = Manifest(
        schemaVersion=1, frames=[_frame("missing"), _frame("empty"), _frame("candidate")]
    )
    candidate = Detection((0, 25, 200, 50), 0.82)

    output = build_people_results(
        manifest,
        [
            SceneInference("candidate", "CAM1", InferenceResult(200, 100, (candidate,))),
            SceneInference("empty", "CAM1", InferenceResult(200, 100, ())),
        ],
    )

    assert [(row.sceneId, row.cameraId, row.source) for row in output.results] == [
        ("missing", "CAM1", "UNAVAILABLE"),
        ("empty", "CAM1", "MODEL_OUTPUT"),
        ("candidate", "CAM1", "MODEL_OUTPUT"),
    ]
    assert [row.detections for row in output.results[:2]] == [[], []]
    assert [box.model_dump() for box in output.results[2].detections] == [
        {"bbox": [0, 0.25, 1, 0.5], "score": 0.82, "inWater": True, "dwellSeconds": None}
    ]


@pytest.mark.parametrize(
    ("inferences", "error"),
    [
        ([SceneInference("other", "CAM1", None)], "missing from the manifest"),
        (
            [SceneInference("demo", "CAM1", None), SceneInference("demo", "CAM1", None)],
            "duplicate inference sceneId",
        ),
        ([SceneInference("demo", "CAM2", None)], "cameraId CAM2 != manifest CAM1"),
        ([SceneInference("demo", "CAM1", InferenceResult(201, 100, ()))], "inference size"),
        (
            [
                SceneInference(
                    "demo", "CAM1", InferenceResult(200, 100, (Detection((0, 0, 201, 20), 0.8),))
                )
            ],
            "invalid detection",
        ),
    ],
)
def test_rejects_results_that_cannot_be_joined_safely(
    inferences: list[SceneInference], error: str
) -> None:
    manifest = Manifest(schemaVersion=1, frames=[_frame("demo")])

    with pytest.raises(PeopleResultsError, match=error):
        build_people_results(manifest, inferences)


def test_rejects_duplicate_scene_ids_in_manifest() -> None:
    manifest = Manifest(schemaVersion=1, frames=[_frame("demo"), _frame("demo")])

    with pytest.raises(PeopleResultsError, match="duplicate manifest sceneId"):
        build_people_results(manifest, [])
