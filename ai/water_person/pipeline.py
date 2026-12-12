import argparse
import json
import math
import os
import sys
from pathlib import Path

from shapely.geometry import Point, Polygon

from app.ripeye.build_bundle import Manifest, RipDetection, RipResult, RipResults

from .config import InferenceConfig
from .geometry import suppress_overlaps
from .image import read_image
from .inference import infer_image
from .model import InferenceResult, ModelError, load_detector
from .people_results import SceneInference, build_people_results

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MASKS = ROOT / "water_person/camera_masks.json"
DEFAULT_PERSON = ROOT / "water_person/weights/glory.pt"
DEFAULT_RIP = ROOT / "rip_current/weights/run2/best.pt"


def analyze_frame(frame, image_path, rip_model, person_detector, masks):
    image = read_image(image_path)
    if image.size != (frame.frameWidth, frame.frameHeight):
        raise ValueError(f"{frame.sceneId}: image size differs from manifest")
    if frame.cameraId not in masks:
        raise ValueError(f"{frame.sceneId}: missing camera mask for {frame.cameraId}")
    mask = masks[frame.cameraId]
    if tuple(mask["image_size"]) != image.size:
        raise ValueError(f"{frame.sceneId}: camera mask dimensions differ")
    polygon = Polygon(mask["polygon"])
    if polygon.is_empty or not polygon.is_valid:
        raise ValueError(f"{frame.sceneId}: invalid camera mask")
    (prediction,) = rip_model.predict(
        source=image, imgsz=800, conf=0.25, classes=[0], device="cpu", verbose=False
    )
    if prediction.boxes is None:
        raise ModelError(f"{frame.sceneId}: missing rip detection stream")
    config = InferenceConfig(tile_size=160, input_size=320, confidence=0.50)
    people = []
    rip = []
    for coordinates, score in zip(
        prediction.boxes.xyxy.tolist(), prediction.boxes.conf.tolist(), strict=True
    ):
        x0, y0, x1, y1 = coordinates
        left, top = max(0, math.floor(x0)), max(0, math.floor(y0))
        right, bottom = min(image.width, math.ceil(x1)), min(image.height, math.ceil(y1))
        if not (
            0 <= x0 < x1 <= image.width
            and 0 <= y0 < y1 <= image.height
            and left < right
            and top < bottom
        ):
            raise ValueError(f"{frame.sceneId}: invalid rip coordinates")
        rip.append(
            RipDetection(
                bbox=[x0 / image.width, y0 / image.height, x1 / image.width, y1 / image.height],
                score=score,
            )
        )
        result = infer_image(image_path, (left, top, right, bottom), person_detector, config)
        for hit in result.detections:
            bx0, by0, bx1, by1 = hit.bbox
            cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
            if x0 <= cx < x1 and y0 <= cy < y1 and polygon.covers(Point(cx, by1)):
                people.append(hit)
    return rip, InferenceResult(image.width, image.height, suppress_overlaps(people, config))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyze archived rip-current and water-person scenes"
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--rip-out", type=Path, required=True)
    parser.add_argument("--people-out", type=Path, required=True)
    parser.add_argument("--person-weights", type=Path, default=DEFAULT_PERSON)
    parser.add_argument("--rip-weights", type=Path, default=DEFAULT_RIP)
    parser.add_argument("--masks", type=Path, default=DEFAULT_MASKS)
    args = parser.parse_args()
    os.environ.setdefault("YOLO_OFFLINE", "true")
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    from ultralytics import YOLO

    manifest = Manifest.model_validate_json(args.manifest.read_bytes())
    if len({frame.sceneId for frame in manifest.frames}) != len(manifest.frames):
        parser.error("duplicate manifest sceneId")
    masks = json.loads(args.masks.read_bytes())["cameras"]
    rip_model = YOLO(str(args.rip_weights))
    if rip_model.task != "detect" or rip_model.names != {0: "rip_current"}:
        parser.error("rip checkpoint must contain the rip_current detection class")
    person_detector = load_detector(args.person_weights)
    source = args.manifest.parent.resolve()
    rips = []
    people = []
    for frame in manifest.frames:
        image = (source / frame.relativeImagePath).resolve()
        if not image.is_relative_to(source):
            parser.error(f"{frame.sceneId}: image escapes manifest directory")
        try:
            detections, result = analyze_frame(frame, image, rip_model, person_detector, masks)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"{frame.sceneId}: {error}", file=sys.stderr)
            rips.append(
                RipResult(
                    sceneId=frame.sceneId,
                    cameraId=frame.cameraId,
                    source="UNAVAILABLE",
                    detections=[],
                )
            )
            people.append(SceneInference(frame.sceneId, frame.cameraId, None))
            continue
        rips.append(
            RipResult(
                sceneId=frame.sceneId,
                cameraId=frame.cameraId,
                source="MODEL_OUTPUT",
                detections=detections,
            )
        )
        people.append(SceneInference(frame.sceneId, frame.cameraId, result))
    args.rip_out.write_text(
        RipResults(schemaVersion=1, results=rips).model_dump_json(indent=2) + "\n"
    )
    args.people_out.write_text(
        build_people_results(manifest, people).model_dump_json(indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
