import pytest
from PIL import Image

from ai.water_person.config import InferenceConfig
from ai.water_person.inference import InferenceResult, infer_image
from ai.water_person.model import Detection, ModelError


def test_inference_crops_water_restores_and_deduplicates_shared_detections(tmp_path):
    path = tmp_path / "cctv.png"
    image = Image.new("RGB", (90, 70), "brown")
    image.paste((0, 0, 255), (10, 20, 70, 60))
    image.save(path)

    def detect(tiles, config):
        assert [tile.size for tile in tiles] == [(40, 40), (40, 40)]
        assert all(tile.getpixel((0, 0)) == (0, 0, 255) for tile in tiles)
        assert config.tile_size == 40
        return [
            [Detection((25, 4, 33, 12), 0.9)],
            [Detection((5, 4, 13, 12), 0.7), Detection((20, 10, 25, 15), 0.1)],
        ]

    assert infer_image(path, (10, 20, 70, 60), detect, InferenceConfig(tile_size=40)) == (
        InferenceResult(90, 70, (Detection((35, 24, 43, 32), 0.9),))
    )


def test_empty_and_incomplete_detector_outputs_have_distinct_results(tmp_path):
    path = tmp_path / "cctv.png"
    Image.new("RGB", (15, 30)).save(path)
    region = (0, 0, 15, 30)
    assert infer_image(path, region, lambda *_: [[]]) == InferenceResult(15, 30, ())
    with pytest.raises(ModelError, match="different number"):
        infer_image(path, region, lambda *_: [])
