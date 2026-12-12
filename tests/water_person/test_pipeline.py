from pathlib import Path

import pytest
from PIL import Image

from ai.water_person.model import Detection
from ai.water_person.pipeline import analyze_frame
from app.ripeye.build_bundle import Frame


class FakeBoxes:
    class Values:
        def __init__(self, value):
            self.value = value

        def tolist(self):
            return self.value

    xyxy = Values([[0, 0, 100, 100]])
    conf = Values([0.8])


class FakeRip:
    names = {0: "rip_current"}

    def predict(self, **kwargs):
        return [type("Result", (), {"boxes": FakeBoxes()})()]


def test_bottom_center_controls_water_mask(tmp_path: Path):
    image = tmp_path / "camera.png"
    Image.new("RGB", (100, 100)).save(image)
    frame = Frame(
        sceneId="s",
        cameraId="CAM",
        groupId="g",
        relativeImagePath="camera.png",
        frameWidth=100,
        frameHeight=100,
        split="DEMO",
    )
    masks = {"CAM": {"image_size": [100, 100], "polygon": [[0, 0], [100, 0], [100, 50], [0, 50]]}}

    def person(tiles, config):
        return [[Detection((10, 30, 20, 50), 0.9), Detection((30, 40, 40, 60), 0.8)]]

    rip, result = analyze_frame(frame, image, FakeRip(), person, masks)
    assert len(rip) == 1
    assert [item.bbox for item in result.detections] == [(10, 30, 20, 50)]


def test_missing_camera_mask_is_not_an_empty_detection(tmp_path: Path):
    image = tmp_path / "camera.png"
    Image.new("RGB", (100, 100)).save(image)
    frame = Frame(
        sceneId="s",
        cameraId="MISSING",
        groupId="g",
        relativeImagePath="camera.png",
        frameWidth=100,
        frameHeight=100,
        split="DEMO",
    )
    with pytest.raises(ValueError, match="missing camera mask"):
        analyze_frame(frame, image, FakeRip(), lambda *_: [[]], {})


def test_image_dimensions_must_match_mask(tmp_path: Path):
    image = tmp_path / "camera.png"
    Image.new("RGB", (100, 100)).save(image)
    frame = Frame(
        sceneId="s",
        cameraId="CAM",
        groupId="g",
        relativeImagePath="camera.png",
        frameWidth=100,
        frameHeight=100,
        split="DEMO",
    )
    masks = {"CAM": {"image_size": [1920, 1080], "polygon": [[0, 0], [100, 0], [0, 100]]}}
    with pytest.raises(ValueError, match="mask dimensions"):
        analyze_frame(frame, image, FakeRip(), lambda *_: [[]], masks)


def test_no_rip_box_is_successful_empty_result(tmp_path: Path):
    image = tmp_path / "camera.png"
    Image.new("RGB", (100, 100)).save(image)
    frame = Frame(
        sceneId="s",
        cameraId="CAM",
        groupId="g",
        relativeImagePath="camera.png",
        frameWidth=100,
        frameHeight=100,
        split="DEMO",
    )
    masks = {"CAM": {"image_size": [100, 100], "polygon": [[0, 0], [100, 0], [0, 100]]}}

    class EmptyRip:
        def predict(self, **kwargs):
            boxes = type(
                "Boxes", (), {"xyxy": FakeBoxes.Values([]), "conf": FakeBoxes.Values([])}
            )()
            return [type("Result", (), {"boxes": boxes})()]

    rip, result = analyze_frame(frame, image, EmptyRip(), lambda *_: [[]], masks)
    assert rip == []
    assert result.detections == ()
