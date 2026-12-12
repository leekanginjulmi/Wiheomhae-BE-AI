from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InferenceConfig:
    tile_size: int = 320
    input_size: int = 320
    overlap_percent: int = 20
    confidence: float = 0.25
    nms_iou: float = 0.55
    device: str = "cpu"

    def __post_init__(self) -> None:
        if self.tile_size <= 0:
            raise ValueError("tile size must be positive")
        if self.input_size < 32 or self.input_size % 32:
            raise ValueError("input size must be a positive multiple of 32")
        if not 0 <= self.overlap_percent < 100:
            raise ValueError("overlap must be between 0 and 99 percent")
        if not 0 < self.confidence <= 1:
            raise ValueError("confidence must be within (0, 1]")
        if not 0 < self.nms_iou < 1:
            raise ValueError("NMS IoU must be within (0, 1)")
        if not self.device.strip():
            raise ValueError("device must not be blank")


DEFAULT_CONFIG = InferenceConfig()
