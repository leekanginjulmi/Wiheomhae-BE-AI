import pytest

from ai.water_person.config import InferenceConfig
from ai.water_person.geometry import restore_detection, suppress_overlaps, tile_bounds
from ai.water_person.model import Detection


def test_tile_grid_covers_the_entire_water_roi_without_duplicates():
    roi = (10, 20, 110, 93)
    tiles = list(tile_bounds((150, 110), roi, InferenceConfig(tile_size=40)))
    assert [x for x, y, _, _ in tiles if y == 20] == [10, 42, 70]
    assert len(tiles) == len(set(tiles))
    covered = {(x, y) for a, b, c, d in tiles for x in range(a, c) for y in range(b, d)}
    assert covered == {(x, y) for x in range(10, 110) for y in range(20, 93)}


def test_small_water_roi_emits_one_native_crop():
    roi = (2, 3, 20, 15)
    assert list(tile_bounds((50, 40), roi, InferenceConfig())) == [roi]


@pytest.mark.parametrize("roi", [(0, 0, 0, 10), (-1, 0, 10, 10), (1, 2, 32, 10), (1.2, 2, 7, 8)])
def test_invalid_water_rois_are_rejected(roi):
    with pytest.raises(ValueError, match="water ROI"):
        list(tile_bounds((20, 20), roi, InferenceConfig()))


def test_restore_detection_clips_in_tile_pixels_before_adding_origin():
    tile = (70, 40, 90, 60)
    candidate = Detection((-2, 3, 22, 16), 0.8)
    assert restore_detection(candidate, tile) == Detection((70, 43, 90, 56), 0.8)


@pytest.mark.parametrize("box", [(21, 2, 23, 6), (10, 2, 9, 6), (0, 2, float("inf"), 6)])
def test_restore_discards_empty_reversed_or_non_finite_boxes(box):
    assert restore_detection(Detection(box, 0.8), (70, 40, 90, 60)) is None


def test_nms_keeps_best_overlap_and_excludes_low_scores():
    lower = Detection((1, 1, 10, 10), 0.6)
    higher = Detection((2, 1, 11, 10), 0.9)
    separate = Detection((30, 30, 40, 40), 0.25)
    noise = Detection((1, 20, 6, 27), 0.24)
    assert suppress_overlaps((lower, separate, higher, noise), InferenceConfig()) == (
        higher,
        separate,
    )
