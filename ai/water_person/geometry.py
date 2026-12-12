from collections.abc import Iterable, Iterator
from math import isfinite

from .config import InferenceConfig
from .model import Box, Detection

type PixelRect = tuple[int, int, int, int]


def tile_bounds(
    image_size: tuple[int, int], water_roi: PixelRect, config: InferenceConfig
) -> Iterator[PixelRect]:
    width, height = image_size
    x0, y0, x1, y1 = water_roi
    if any(type(value) is not int for value in water_roi) or not (
        0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
    ):
        raise ValueError("water ROI must be a non-empty pixel rectangle inside the image")

    tile_width = min(x1 - x0, config.tile_size)
    tile_height = min(y1 - y0, config.tile_size)
    for y in _starts(y0, y1, tile_height, config.overlap_percent):
        for x in _starts(x0, x1, tile_width, config.overlap_percent):
            yield x, y, x + tile_width, y + tile_height


def _starts(start: int, stop: int, size: int, overlap_percent: int) -> Iterator[int]:
    last = stop - size
    stride = max(1, size * (100 - overlap_percent) // 100)
    yield from range(start, last, stride)
    yield last


def restore_detection(detection: Detection, tile: PixelRect) -> Detection | None:
    if not all(map(isfinite, detection.bbox)):
        return None
    left, top, right, bottom = tile
    width, height = right - left, bottom - top
    x0, y0, x1, y1 = detection.bbox
    original = (
        left + min(max(x0, 0), width),
        top + min(max(y0, 0), height),
        left + min(max(x1, 0), width),
        top + min(max(y1, 0), height),
    )
    if original[0] >= original[2] or original[1] >= original[3]:
        return None
    return Detection(original, detection.score)


def suppress_overlaps(
    detections: Iterable[Detection], config: InferenceConfig
) -> tuple[Detection, ...]:
    candidates = (item for item in detections if config.confidence <= item.score <= 1)
    kept: list[Detection] = []
    for candidate in sorted(candidates, key=lambda item: item.score, reverse=True):
        if all(_iou(candidate.bbox, winner.bbox) <= config.nms_iou for winner in kept):
            kept.append(candidate)
    return tuple(kept)


def _iou(first: Box, second: Box) -> float:
    shared_width = max(0, min(first[2], second[2]) - max(first[0], second[0]))
    shared_height = max(0, min(first[3], second[3]) - max(first[1], second[1]))
    shared = shared_width * shared_height
    first_area = (first[2] - first[0]) * (first[3] - first[1])
    second_area = (second[2] - second[0]) * (second[3] - second[1])
    return shared / (first_area + second_area - shared)
