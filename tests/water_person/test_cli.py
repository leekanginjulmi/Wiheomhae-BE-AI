import json

import pytest
from PIL import Image

from ai.water_person import cli
from ai.water_person.model import Detection


def test_cli_returns_pixel_boxes_and_confidence(tmp_path, monkeypatch, capsys):
    image = tmp_path / "cctv.png"
    Image.new("RGB", (50, 40)).save(image)

    def load(path):
        assert path.name == "example.pt"
        return lambda tiles, config: [[Detection((1, 2, 10, 12), 0.9)]]

    monkeypatch.setattr(cli, "load_detector", load)
    cli.main([str(image), "--weights", "example.pt", "--roi", "7", "8", "30", "35"])

    assert json.loads(capsys.readouterr().out) == {
        "width": 50,
        "height": 40,
        "detections": [{"bbox": [8, 10, 17, 20], "score": 0.9}],
    }


def test_cli_missing_weights_exits_without_empty_prediction(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["cctv.jpg", "--weights", "missing.pt", "--roi", "0", "0", "10", "10"])
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert "expected a local .pt checkpoint" in captured.err
    assert captured.out == ""
