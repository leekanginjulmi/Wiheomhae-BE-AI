"""bundle.v1.json 스키마와 로더 (명세 §4)."""

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

log = logging.getLogger("ripeye.bundle")

ZoneId = Literal[
    "A", "B", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15"
]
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
    # 이안류 구간 안에 머문 시간(초). AI 분석이 계산해 넣는다.
    # 없으면 체류 미확인으로 보고 자동 요청을 만들지 않는다.
    dwellSeconds: float | None = Field(default=None, ge=0)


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


class Playback(BaseModel):
    """구역별 재생 순서. 시연에서 장면이 intervalSeconds마다 다음 프레임으로 바뀐다."""

    model_config = ConfigDict(extra="forbid")

    zoneId: ZoneId
    intervalSeconds: float = Field(default=3.0, gt=0)
    sceneIds: list[str] = Field(min_length=1)


class Bundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal[1]
    scenes: list[Scene]
    playbacks: list[Playback] = Field(default_factory=list)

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
    playbacks: dict[str, Playback] = field(default_factory=dict)


def _bare(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name


def validate_file(path: Path) -> tuple[LoadedBundle | None, list[str]]:
    """번들을 검사해 (LoadedBundle, []) 또는 (None, 위반 목록 전체)를 돌려준다."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        return None, [f"read: {e}"]
    except ValueError as e:
        return None, [f"json: {e}"]

    errors: list[str] = []
    bundle: Bundle | None = None
    try:
        bundle = Bundle.model_validate(raw)
    except ValidationError as e:
        errors += [f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}" for x in e.errors()]

    # 이미지 존재 검사는 스키마 오류와 별개로 원본 JSON에서 수행해 위반을 한 번에 모은다.
    assets_dir = (path.parent / "assets").resolve()
    media: dict[str, Path] = {}
    scenes = raw.get("scenes") if isinstance(raw, dict) else None
    for i, sc in enumerate(scenes if isinstance(scenes, list) else []):
        name = sc.get("mediaPath") if isinstance(sc, dict) else None
        if not isinstance(name, str) or not _bare(name):
            continue  # 이름 형식 위반은 스키마 검사가 보고한다
        f = (assets_dir / name).resolve()
        if f.parent != assets_dir or not f.is_file():
            errors.append(f"scenes.{i}.mediaPath: file not found in assets/: {name}")
        else:
            media[name] = f

    if bundle is not None:
        from app.ripeye.assessment import assessment_violations  # 순환 import 방지

        for i, scene in enumerate(bundle.scenes):
            problem = assessment_violations(scene)
            if problem:
                errors.append(f"scenes.{i}.assessment ({scene.sceneId}): {problem}")

        errors += playback_violations(bundle)

    if errors or bundle is None:
        return None, errors
    return (
        LoadedBundle(
            {s.sceneId: s for s in bundle.scenes},
            assets_dir,
            media,
            {p.zoneId: p for p in bundle.playbacks},
        ),
        [],
    )


def playback_violations(bundle: Bundle) -> list[str]:
    """재생 목록 위반을 전부 모아 돌려준다(없는 장면, 다른 구역의 장면, 구역 중복)."""
    errors: list[str] = []
    zones = {s.sceneId: s.zoneId for s in bundle.scenes}
    seen: set[str] = set()
    for i, pb in enumerate(bundle.playbacks):
        if pb.zoneId in seen:
            errors.append(f"playbacks.{i}.zoneId: duplicate playback for zone {pb.zoneId}")
        seen.add(pb.zoneId)
        for sid in pb.sceneIds:
            if sid not in zones:
                errors.append(f"playbacks.{i}.sceneIds: unknown sceneId {sid}")
            elif zones[sid] != pb.zoneId:
                errors.append(
                    f"playbacks.{i}.sceneIds: {sid} belongs to zone {zones[sid]}, not {pb.zoneId}"
                )
    return errors


def load_bundle(configured: str | None) -> LoadedBundle | None:
    """RIPEYE_BUNDLE_PATH → 검증 실패 시 fixtures 모의 번들 → 둘 다 불가면 None."""
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    candidates.append(FIXTURE_BUNDLE)
    for i, path in enumerate(candidates):
        loaded, errors = validate_file(path)
        if loaded is None:
            log.error(
                "bundle invalid: %s (%d violations)\n  - %s",
                path,
                len(errors),
                "\n  - ".join(errors),
            )
            continue
        if configured and i > 0:
            log.error("using fixture bundle instead of %s", configured)
        log.info("bundle loaded: %s (%d scenes)", path, len(loaded.scenes))
        return loaded
    return None
