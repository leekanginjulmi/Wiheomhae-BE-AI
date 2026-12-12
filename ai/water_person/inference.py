from dataclasses import dataclass
from itertools import batched
from pathlib import Path

from .config import DEFAULT_CONFIG, InferenceConfig
from .geometry import PixelRect, restore_detection, suppress_overlaps, tile_bounds
from .image import read_image
from .model import Detection, ModelError, TileDetector


@dataclass(frozen=True, slots=True)
class InferenceResult:
    width: int
    height: int
    detections: tuple[Detection, ...]


def infer_image(
    path: Path,
    water_roi: PixelRect,
    detector: TileDetector,
    config: InferenceConfig = DEFAULT_CONFIG,
) -> InferenceResult:
    image = read_image(path)
    detections = []
    for tiles in batched(tile_bounds(image.size, water_roi, config), 8):
        predictions = detector([image.crop(tile) for tile in tiles], config)
        if len(predictions) != len(tiles):
            raise ModelError("detector returned a different number of results than input tiles")
        for tile, candidates in zip(tiles, predictions, strict=True):
            for local in candidates:
                original = restore_detection(local, tile)
                if original is not None:
                    detections.append(original)

    return InferenceResult(*image.size, suppress_overlaps(detections, config))
