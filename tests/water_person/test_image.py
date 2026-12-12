import pytest
from PIL import Image

from ai.water_person.image import ImageInputError, read_image


@pytest.mark.parametrize("extension", ["png", "jpg"])
def test_read_image_preserves_pixel_dimensions(tmp_path, extension):
    path = tmp_path / f"frame.{extension}"
    Image.new("L", (40, 32)).save(path)
    frame = read_image(path)
    assert frame.size == (40, 32)
    assert frame.mode == "RGB"


@pytest.mark.parametrize("exists", [True, False])
def test_missing_or_unreadable_file_is_not_an_empty_detection(tmp_path, exists):
    path = tmp_path / "bad.jpg"
    if exists:
        path.write_bytes(b"not an image")
    with pytest.raises(ImageInputError, match="cannot read image"):
        read_image(path)


def test_animated_format_is_rejected(tmp_path):
    path = tmp_path / "frame.gif"
    Image.new("RGB", (12, 12)).save(path)
    with pytest.raises(ImageInputError, match="expected a JPEG or PNG"):
        read_image(path)
