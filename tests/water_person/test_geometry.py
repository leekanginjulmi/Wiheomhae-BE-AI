import pytest

from ai.water_person.config import InferenceConfig
from ai.water_person.geometry import tile_bounds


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
