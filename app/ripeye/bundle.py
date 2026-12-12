"""bundle.v1.json 스키마와 로더 (명세 §4)."""

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

log = logging.getLogger("ripeye.bundle")

ZoneId = Literal["A", "B"]
Source = Literal["MODEL_OUTPUT", "SIMULATED", "UNAVAILABLE"]
Assessment = Literal["UNASSESSABLE", "REVIEW_FIRST", "RIP_SUSPECTED", "NO_SIGNAL"]

FIXTURE_BUNDLE = Path(__file__).resolve().parents[2] / "fixtures" / "bundle.v1.json"


class _Det(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bbox: list[float]
    score: float | None = Field(default=None, ge=0, le=1)

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v: list[float]) -> list[float]:
        if len(v) != 4:
            raise ValueError("bbox must have 4 numbers")
        x1, y1, x2, y2 = v
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError("bbox must satisfy 0<=x1<x2<=1 and 0<=y1<y2<=1")
        return v


class RipDetection(_Det):
    pass


class PersonDetection(_Det):
    inWater: bool | None = None


class RipGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    detections: list[RipDetection]

    @model_validator(mode="after")
    def _unavailable_empty(self):
        if self.source == "UNAVAILABLE" and self.detections:
            raise ValueError("UNAVAILABLE requires empty detections")
        return self


class PeopleGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    detections: list[PersonDetection]

    @model_validator(mode="after")
    def _unavailable_empty(self):
        if self.source == "UNAVAILABLE" and self.detections:
            raise ValueError("UNAVAILABLE requires empty detections")
        return self


class Scene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sceneId: str = Field(min_length=1)
    cameraId: str = Field(min_length=1)
    zoneId: ZoneId
    capturedAt: str | None = None
    mediaPath: str | None = None
    inputMode: Literal["ARCHIVE", "SIMULATED"]
    assessment: Assessment
    rip: RipGroup
    people: PeopleGroup

    @field_validator("mediaPath")
    @classmethod
    def _filename_only(cls, v: str | None) -> str | None:
        if v is not None and (not v or "/" in v or "\\" in v or v in {".", ".."} or ".." in v):
            raise ValueError("mediaPath must be a bare filename")
        return v


class Bundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal[1]
    scenes: list[Scene]

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [s.sceneId for s in self.scenes]
        if len(ids) != len(set(ids)):
            raise ValueError("sceneId must be unique")
        return self


@dataclass(frozen=True)
class LoadedBundle:
    scenes: dict[str, Scene]
    assets_dir: Path
    # 번들이 허용한 파일명 → 실제 경로. 요청 파일명은 이 키로만 조회한다.
    media: dict[str, Path]


def _load(path: Path) -> LoadedBundle:
    bundle = Bundle.model_validate(json.loads(path.read_text(encoding="utf-8")))
    assets_dir = (path.parent / "assets").resolve()
    media: dict[str, Path] = {}
    for scene in bundle.scenes:
        if scene.mediaPath is None:
            continue
        f = (assets_dir / scene.mediaPath).resolve()
        if f.parent != assets_dir or not f.is_file():
            raise ValueError(f"mediaPath not found: {scene.mediaPath}")
        media[scene.mediaPath] = f
    return LoadedBundle({s.sceneId: s for s in bundle.scenes}, assets_dir, media)


def load_bundle(configured: str | None) -> LoadedBundle | None:
    """RIPEYE_BUNDLE_PATH → 검증 실패 시 fixtures 모의 번들 → 둘 다 불가면 None."""
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    candidates.append(FIXTURE_BUNDLE)
    for i, path in enumerate(candidates):
        try:
            loaded = _load(path)
        except (OSError, ValueError, ValidationError) as e:
            log.error("bundle load failed: %s: %s", path, e)
            continue
        if configured and i > 0:
            log.error("using fixture bundle instead of %s", configured)
        log.info("bundle loaded: %s (%d scenes)", path, len(loaded.scenes))
        return loaded
    return None
