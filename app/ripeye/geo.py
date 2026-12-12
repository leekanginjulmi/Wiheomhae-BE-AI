"""영상 좌표 → 지도 좌표 변환 (구역·카메라마다 4점 보정, 평면 투영 변환).

영상(정규화 0~1)의 기준점 4곳과 지도의 같은 위치 4곳을 짝지으면 8개 미지수의 연립방정식이
풀리고, 그 결과로 영상의 어느 점이든 지도 위 위치로 옮길 수 있다. 바다·해변을 평평한
면으로 보는 근사이므로 기준점에서 멀어질수록 오차가 커진다(docs/map-coordinate-proposal.md).
"""

import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.ripeye.bundle import ZoneId

log = logging.getLogger("ripeye.geo")

EPS = 1e-9
MIN_RELATIVE_AREA = 1e-3  # 삼각형 넓이 / (가장 긴 변)²: 값의 규모(미터·경위도)와 무관한 일직선 기준

Point = tuple[float, float]


def _area(a: Point, b: Point, c: Point) -> float:
    return abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2


def _degenerate(points: list[Point]) -> bool:
    """네 점 중 어느 세 점이라도 일직선이거나 겹치면 변환이 하나로 정해지지 않는다.

    값의 규모에 영향받지 않도록 넓이를 가장 긴 변의 제곱으로 나눈 비율로 판단한다
    (경위도처럼 값 범위가 0.001 수준인 지도 좌표도 정상 처리).
    """
    n = len(points)
    for i in range(n):
        for j in range(i + 1, n):
            for k in range(j + 1, n):
                a, b, c = points[i], points[j], points[k]
                longest = max(math.dist(a, b), math.dist(b, c), math.dist(a, c))
                if longest < EPS or _area(a, b, c) / (longest * longest) < MIN_RELATIVE_AREA:
                    return True
    return False


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """부분 피벗 가우스 소거. 특이행렬이면 ValueError."""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < EPS:
            raise ValueError("singular calibration points")
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(col + 1, n):
            f = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= f * a[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (a[i][n] - sum(a[i][j] * x[j] for j in range(i + 1, n))) / a[i][i]
    return x


class Homography:
    def __init__(self, image: list[Point], target: list[Point]) -> None:
        if len(image) != 4 or len(target) != 4:
            raise ValueError("exactly 4 point pairs are required")
        if _degenerate(image) or _degenerate(target):
            raise ValueError("calibration points must not be collinear or duplicated")
        m: list[list[float]] = []
        rhs: list[float] = []
        for (x, y), (u, v) in zip(image, target, strict=True):
            m.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
            rhs.append(u)
            m.append([0, 0, 0, x, y, 1, -v * x, -v * y])
            rhs.append(v)
        self.h = _solve(m, rhs)

    def project(self, x: float, y: float) -> Point | None:
        """지도 좌표. 투영 분모가 0 이하(카메라 뒤쪽·수평선 너머)면 None."""
        h = self.h
        w = h[6] * x + h[7] * y + 1
        if w <= EPS:
            return None
        u = (h[0] * x + h[1] * y + h[2]) / w
        v = (h[3] * x + h[4] * y + h[5]) / w
        if not (math.isfinite(u) and math.isfinite(v)):
            return None
        return u, v


class ZoneCalibration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: str = Field(min_length=1)
    image: list[list[float]]
    map: list[list[float]]

    @field_validator("image", "map")
    @classmethod
    def _four_pairs(cls, v: list[list[float]]) -> list[list[float]]:
        if len(v) != 4 or any(len(p) != 2 or not all(math.isfinite(n) for n in p) for p in v):
            raise ValueError("must be 4 points of [x, y] finite numbers")
        return v

    @field_validator("image")
    @classmethod
    def _image_in_range(cls, v: list[list[float]]) -> list[list[float]]:
        if any(not (0 <= n <= 1) for p in v for n in p):
            raise ValueError("image points must be normalized to 0..1")
        return v


@dataclass(frozen=True)
class MapZone:
    unit: str
    homography: Homography


class Calibration:
    def __init__(self, zones: dict[str, MapZone] | None = None) -> None:
        self.zones = zones or {}

    def has(self, zone_id: str) -> bool:
        return zone_id in self.zones

    def listing(self) -> list[dict[str, Any]]:
        return [{"zoneId": z, "unit": m.unit} for z, m in self.zones.items()]

    def map_view(self, zone_id: str, scene: Any) -> dict[str, Any] | None:
        """사람 발 위치(박스 하단 중앙)와 이안류 박스 네 모서리를 지도 좌표로 옮긴다."""
        zone = self.zones.get(zone_id)
        if zone is None or scene is None:
            return None

        def pt(x: float, y: float) -> dict[str, float] | None:
            p = zone.homography.project(x, y)
            return None if p is None else {"x": round(p[0], 9), "y": round(p[1], 9)}

        people = [pt((d.bbox[0] + d.bbox[2]) / 2, d.bbox[3]) for d in scene.people.detections]
        rip = []
        for d in scene.rip.detections:
            x1, y1, x2, y2 = d.bbox
            corners = [pt(x1, y1), pt(x2, y1), pt(x2, y2), pt(x1, y2)]
            rip.append(None if any(c is None for c in corners) else corners)
        return {"unit": zone.unit, "people": people, "rip": rip}


def load_calibration(path: str | None) -> Calibration:
    """보정 파일을 읽는다. 없거나 깨지면 변환 없이(빈 보정) 서버는 정상 기동한다."""
    if not path:
        return Calibration()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.error("calibration unreadable: %s (%s): map positions disabled", path, e)
        return Calibration()
    if (
        not isinstance(raw, dict)
        or raw.get("schemaVersion") != 1
        or not isinstance(raw.get("zones"), dict)
    ):
        log.error("calibration invalid: need schemaVersion 1 and a zones object: %s", path)
        return Calibration()
    valid_zones = set(get_args(ZoneId))
    zones: dict[str, MapZone] = {}
    errors: list[str] = []
    for zone_id, body in raw["zones"].items():
        if zone_id not in valid_zones:
            errors.append(f"{zone_id}: unknown zone")
            continue
        try:
            cal = ZoneCalibration.model_validate(body)
            image = [(p[0], p[1]) for p in cal.image]
            target = [(p[0], p[1]) for p in cal.map]
            zones[zone_id] = MapZone(cal.unit, Homography(image, target))
        except (ValidationError, ValueError) as e:
            errors.append(f"{zone_id}: {str(e).splitlines()[0] if str(e) else e}")
    if errors:
        log.error("calibration: %d zone(s) skipped\n  - %s", len(errors), "\n  - ".join(errors))
    log.info("calibration loaded: %s (%d zones)", path, len(zones))
    return Calibration(zones)
