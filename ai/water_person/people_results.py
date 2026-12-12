from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import ValidationError

from app.ripeye.build_bundle import Frame, Manifest, PeopleResult, PeopleResults
from app.ripeye.bundle import PersonDetection

from .model import InferenceResult


class PeopleResultsError(ValueError):
    def __init__(self, scene_id: str, detail: str) -> None:
        self.scene_id = scene_id
        super().__init__(f"{scene_id}: {detail}")


@dataclass(frozen=True, slots=True)
class SceneInference:
    scene_id: str
    camera_id: str
    result: InferenceResult | None


def _convert_frame(frame: Frame, result: InferenceResult | None) -> PeopleResult:
    if result is None:
        return PeopleResult(
            sceneId=frame.sceneId, cameraId=frame.cameraId, source="UNAVAILABLE", detections=[]
        )
    if (result.width, result.height) != (frame.frameWidth, frame.frameHeight):
        raise PeopleResultsError(
            frame.sceneId,
            f"inference size {result.width}x{result.height} != "
            f"manifest {frame.frameWidth}x{frame.frameHeight}",
        )
    detections = []
    for detection in result.detections:
        x1, y1, x2, y2 = detection.bbox
        try:
            detections.append(
                PersonDetection(
                    bbox=[
                        x1 / result.width,
                        y1 / result.height,
                        x2 / result.width,
                        y2 / result.height,
                    ],
                    score=detection.score,
                    inWater=True,
                    dwellSeconds=None,
                )
            )
        except ValidationError as error:
            raise PeopleResultsError(frame.sceneId, f"invalid detection: {error}") from error
    return PeopleResult(
        sceneId=frame.sceneId, cameraId=frame.cameraId, source="MODEL_OUTPUT", detections=detections
    )


def build_people_results(manifest: Manifest, inferences: Iterable[SceneInference]) -> PeopleResults:
    """Export one result per manifest frame. The manifest retains capture time and zone."""
    frames: dict[str, Frame] = {}
    for frame in manifest.frames:
        if frame.sceneId in frames:
            raise PeopleResultsError(frame.sceneId, "duplicate manifest sceneId")
        frames[frame.sceneId] = frame

    by_scene: dict[str, InferenceResult | None] = {}
    for inference in inferences:
        frame = frames.get(inference.scene_id)
        if frame is None:
            raise PeopleResultsError(inference.scene_id, "sceneId is missing from the manifest")
        if inference.scene_id in by_scene:
            raise PeopleResultsError(inference.scene_id, "duplicate inference sceneId")
        if inference.camera_id != frame.cameraId:
            raise PeopleResultsError(
                inference.scene_id,
                f"inference cameraId {inference.camera_id} != manifest {frame.cameraId}",
            )
        by_scene[inference.scene_id] = inference.result

    return PeopleResults(
        schemaVersion=1,
        results=[_convert_frame(frame, by_scene.get(frame.sceneId)) for frame in manifest.frames],
    )
