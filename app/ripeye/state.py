"""메모리 상태 (명세 §3.2, §3.6, §7). 단일 프로세스·--workers 1 전제."""

import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.ripeye.bundle import LoadedBundle, Scene
from app.ripeye.errors import ApiError
from app.ripeye.requests import RequestBook

# 기존 시연 구역 A·B에 해운대 15구역("1"~"15")을 더한다. 각 구역은 독립 상태다.
NUMBERED_ZONES = tuple(str(i) for i in range(1, 16))
ZONES = ("A", "B", *NUMBERED_ZONES)

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Zone:
    def __init__(self) -> None:
        self.status = "UNCONFIRMED"
        self.version = 0
        self.confirmed_at: str | None = None
        self.message: str | None = None


class RipeyeState:
    def __init__(
        self,
        bundle: LoadedBundle | None,
        clock: Clock = utc_now,
        roster: Any = None,
        escalation_seconds: float = 20.0,
    ) -> None:
        self.bundle = bundle
        self.roster = roster  # app.ripeye.roster.Roster | None
        self.clock = clock
        # 부팅마다 새 값: 프론트가 서버 재시작(상태 초기화)을 알아채는 데 쓴다.
        self.instance_id = uuid.uuid4().hex
        self.started_at = iso(clock())
        self.requests = RequestBook(clock, iso, escalation_seconds)
        self._lock = threading.Lock()
        self._zones = {z: _Zone() for z in ZONES}
        self._scene_id: str | None = None

    # 공개 상태 ---------------------------------------------------------
    def public(self, zone_id: str) -> dict[str, Any]:
        with self._lock:
            return self._public_locked(zone_id)

    def _public_locked(self, zone_id: str) -> dict[str, Any]:
        z = self._zones[zone_id]
        return {
            "demo": True,
            "zoneId": zone_id,
            "closure": {
                "status": z.status,
                "version": z.version,
                "confirmedAt": z.confirmed_at,
                "message": z.message,
            },
            # 공식 관측 키·응답 미확보 → UNAVAILABLE (명세 §3.2, §10)
            "observation": {
                "source": "UNAVAILABLE",
                "observedAt": None,
                "ripIndex": None,
                "waveHeightM": None,
                "wavePeriodS": None,
                "windSpeedMps": None,
            },
        }

    # 통제 게시/해제 ----------------------------------------------------
    def apply_closure(self, zone_id: str, action: str, expected_version: int) -> dict[str, Any]:
        with self._lock:
            z = self._zones[zone_id]
            if expected_version != z.version:
                raise self._conflict(
                    z, f"expectedVersion {expected_version} != current {z.version}"
                )
            allowed = {"PUBLISH": {"UNCONFIRMED", "LIFTED"}, "LIFT": {"CLOSED"}}[action]
            if z.status not in allowed:
                raise self._conflict(z, f"{action} not allowed from {z.status}")
            if action == "PUBLISH":
                z.status, z.message = "CLOSED", f"{zone_id}구역 입수 통제 중"
            else:
                z.status, z.message = "LIFTED", f"{zone_id}구역 통제 해제"
            z.version += 1
            z.confirmed_at = iso(self.clock())
            return self._public_locked(zone_id)

    @staticmethod
    def _conflict(z: _Zone, detail: str) -> ApiError:
        return ApiError(
            409,
            "VERSION_CONFLICT",
            detail,
            currentVersion=z.version,
            currentStatus=z.status,
        )

    # 확인 요청 요약 (요청 기능이 연결되기 전에는 없음) ---------------------
    def request_summary(self, zone_id: str) -> dict[str, Any] | None:
        return self.requests.summary(zone_id)

    # 장면 --------------------------------------------------------------
    def current_scene(self) -> Scene | None:
        with self._lock:
            if self.bundle is None or self._scene_id is None:
                return None
            return self.bundle.scenes[self._scene_id]

    def select_scene(self, scene_id: str) -> Scene:
        with self._lock:
            if self.bundle is None or scene_id not in self.bundle.scenes:
                raise ApiError(404, "SCENE_NOT_FOUND", f"unknown sceneId: {scene_id}")
            self._scene_id = scene_id
            scene = self.bundle.scenes[scene_id]
        self.requests.auto_from_scene(scene)  # state 락 밖: 요청 장부는 자체 락을 쓴다
        return scene
