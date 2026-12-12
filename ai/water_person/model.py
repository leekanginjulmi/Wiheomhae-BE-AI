from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from os import environ
from pathlib import Path
from typing import TYPE_CHECKING

from .config import InferenceConfig

if TYPE_CHECKING:
    from PIL.Image import Image

type Box = tuple[float, float, float, float]
type TileDetector = Callable[[list[Image], InferenceConfig], list[list[Detection]]]


@dataclass(frozen=True, slots=True)
class Detection:
    bbox: Box
    score: float


@dataclass(frozen=True, slots=True)
class InferenceResult:
    width: int
    height: int
    detections: tuple[Detection, ...]


class ModelError(RuntimeError):
    """The checkpoint cannot supply water-person detections."""


def load_detector(weights: Path) -> TileDetector:
    if weights.suffix.lower() != ".pt" or not weights.is_file():
        raise ModelError(f"expected a local .pt checkpoint: {weights}")

    environ.setdefault("YOLO_OFFLINE", "true")
    environ.setdefault("YOLO_AUTOINSTALL", "false")
    try:
        from ultralytics import YOLO
    except ImportError as error:
        raise ModelError("install the water-person inference requirements") from error

    try:
        model = YOLO(str(weights.resolve()))
        class_ids = [label_id for label_id, name in model.names.items() if name == "water_person"]
    except Exception as error:
        raise ModelError(f"cannot load checkpoint: {weights} ({error})") from error
    if model.task != "detect" or len(class_ids) != 1:
        raise ModelError("checkpoint must be a detection model with one water_person class")

    def detect(images: list[Image], config: InferenceConfig) -> list[list[Detection]]:
        try:
            results = model.predict(
                source=images,
                imgsz=config.input_size,
                conf=config.confidence,
                classes=class_ids,
                rect=False,
                iou=0.99,
                device=config.device,
                verbose=False,
            )
        except (OSError, RuntimeError, ValueError) as error:
            raise ModelError(f"tile prediction failed: {error}") from error
        detections = []
        for result in results:
            if result.boxes is None:
                raise ModelError("checkpoint returned a result without a detection box stream")
            detections.append(
                [
                    Detection((x1, y1, x2, y2), score)
                    for (x1, y1, x2, y2), score in zip(
                        result.boxes.xyxy.tolist(), result.boxes.conf.tolist(), strict=True
                    )
                ]
            )
        return detections

    return detect
