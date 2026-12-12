import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .config import DEFAULT_CONFIG, InferenceConfig
from .inference import infer_image
from .model import ModelError, load_detector


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Detect water-person candidates in a CCTV still")
    parser.add_argument("image", type=Path, help="local JPEG or PNG")
    parser.add_argument("--weights", type=Path, required=True, help="local water-person .pt file")
    parser.add_argument(
        "--roi",
        type=int,
        nargs=4,
        required=True,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="water rectangle in the original image pixels",
    )
    parser.add_argument("--tile-size", type=int, default=DEFAULT_CONFIG.tile_size)
    parser.add_argument("--input-size", type=int, default=DEFAULT_CONFIG.input_size)
    parser.add_argument("--overlap-percent", type=int, default=DEFAULT_CONFIG.overlap_percent)
    parser.add_argument("--confidence", type=float, default=DEFAULT_CONFIG.confidence)
    parser.add_argument("--nms-iou", type=float, default=DEFAULT_CONFIG.nms_iou)
    parser.add_argument("--device", default=DEFAULT_CONFIG.device)
    args = parser.parse_args(argv)

    try:
        config = InferenceConfig(
            tile_size=args.tile_size,
            input_size=args.input_size,
            overlap_percent=args.overlap_percent,
            confidence=args.confidence,
            nms_iou=args.nms_iou,
            device=args.device,
        )
        x1, y1, x2, y2 = args.roi
        result = infer_image(args.image, (x1, y1, x2, y2), load_detector(args.weights), config)
    except ValueError as error:
        parser.error(str(error))
    except ModelError as error:
        parser.exit(1, f"{error}\n")

    print(json.dumps(asdict(result), allow_nan=False))


if __name__ == "__main__":
    main()
