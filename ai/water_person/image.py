from pathlib import Path

from PIL import Image


class ImageInputError(ValueError):
    pass


def read_image(path: Path) -> Image.Image:
    try:
        with Image.open(path) as image:
            if image.format not in {"JPEG", "PNG"}:
                raise ImageInputError(f"expected a JPEG or PNG image: {path}")
            return image.convert("RGB")
    except (OSError, Image.DecompressionBombError) as error:
        raise ImageInputError(f"cannot read image: {path} ({error})") from error
