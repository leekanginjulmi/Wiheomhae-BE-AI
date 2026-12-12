import sys
from types import SimpleNamespace

import pytest

from ai.water_person.config import InferenceConfig
from ai.water_person.model import Detection, ModelError, load_detector


def test_missing_checkpoint_is_rejected_before_import(tmp_path):
    with pytest.raises(ModelError, match="local .pt"):
        load_detector(tmp_path / "missing.pt")


def test_local_checkpoint_filters_to_water_person(tmp_path, monkeypatch):
    weights = tmp_path / "local.pt"
    weights.touch()
    calls = []

    def predict(**options):
        calls.append(options)
        boxes = SimpleNamespace(
            xyxy=SimpleNamespace(tolist=lambda: [[1, 2, 3, 4]]),
            conf=SimpleNamespace(tolist=lambda: [0.8]),
        )
        return [SimpleNamespace(boxes=boxes)]

    def yolo(path):
        assert path == str(weights.resolve())
        return SimpleNamespace(
            task="detect", names={0: "other", 3: "water_person"}, predict=predict
        )

    monkeypatch.setitem(sys.modules, "ultralytics", SimpleNamespace(YOLO=yolo))
    inputs = [object()]
    config = InferenceConfig(input_size=640, confidence=0.4)
    assert load_detector(weights)(inputs, config) == [[Detection((1, 2, 3, 4), 0.8)]]
    assert calls[0]["classes"] == [3]
    assert calls[0]["imgsz"] == 640
    assert calls[0]["conf"] == 0.4


def test_generic_person_checkpoint_is_rejected(tmp_path, monkeypatch):
    weights = tmp_path / "generic.pt"
    weights.touch()
    monkeypatch.setitem(
        sys.modules,
        "ultralytics",
        SimpleNamespace(YOLO=lambda _: SimpleNamespace(task="detect", names={0: "person"})),
    )
    with pytest.raises(ModelError, match="water_person"):
        load_detector(weights)


@pytest.mark.parametrize(
    "values",
    [
        {"tile_size": 0},
        {"input_size": 321},
        {"overlap_percent": 100},
        {"confidence": float("nan")},
        {"nms_iou": 0},
        {"device": " "},
    ],
)
def test_invalid_runtime_parameters_are_rejected(values):
    with pytest.raises(ValueError):
        InferenceConfig(**values)
