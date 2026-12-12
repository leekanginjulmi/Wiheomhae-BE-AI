"""메모리 상태 (명세 §3.2, §3.6, §7). 단일 프로세스·--workers 1 전제."""

import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.ripeye.assessment import compute_assessment
from app.ripeye.bundle import LoadedBundle, PeopleGroup, RipGroup, Scene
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


class _Play:
    """구역 하나의 재생 진행. started는 시작 시각, evaluated는 요청 규칙을 적용한 마지막 프레임."""

    def __init__(self, started: datetime, loop: bool) -> None:
        self.started = started
        self.loop = loop
        self.evaluated = -1


class RipeyeState:
    def __init__(
        self,
        bundle: LoadedBundle | None,
        clock: Clock = utc_now,
        roster: Any = None,
        escalation_seconds: float = 20.0,
        calibration: Any = None,
    ) -> None:
        self.bundle = bundle
        self.roster = roster  # app.ripeye.roster.Roster | None
        self.calibration = calibration  # app.ripeye.geo.Calibration | None
        self.clock = clock
        # 부팅마다 새 값: 프론트가 서버 재시작(상태 초기화)을 알아채는 데 쓴다.
        self.instance_id = uuid.uuid4().hex
        self.started_at = iso(clock())
        self.requests = RequestBook(clock, iso, escalation_seconds)
        self._lock = threading.Lock()
        self._zones = {z: _Zone() for z in ZONES}
        self._scene_id: str | None = None
        self._playing: dict[str, _Play] = {}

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

    # 구역별 재생 ---------------------------------------------------------
    def _frame_locked(self, zone_id: str, play: _Play) -> int:
        pb = self.bundle.playbacks[zone_id]  # type: ignore[union-attr]
        elapsed = max(0.0, (self.clock() - play.started).total_seconds())
        idx = int(elapsed // pb.intervalSeconds)
        n = len(pb.sceneIds)
        return idx % n if play.loop else min(idx, n - 1)

    def _due_locked(self) -> list[Scene]:
        """지난 프레임 중 아직 요청 규칙을 적용하지 않은 장면(건너뛴 프레임 포함, 순서대로)."""
        due: list[Scene] = []
        for zone_id, play in self._playing.items():
            pb = self.bundle.playbacks[zone_id]  # type: ignore[union-attr]
            n = len(pb.sceneIds)
            elapsed = max(0.0, (self.clock() - play.started).total_seconds())
            raw = int(elapsed // pb.intervalSeconds)
            if not play.loop:
                raw = min(raw, n - 1)
            first = max(play.evaluated + 1, raw - n + 1)  # 한 바퀴보다 오래 밀리면 마지막 한 바퀴만
            for k in range(first, raw + 1):
                due.append(self.bundle.scenes[pb.sceneIds[k % n]])  # type: ignore[union-attr]
            play.evaluated = max(play.evaluated, raw)
        return due

    def sync_playback(self) -> None:
        """시간이 지나 바뀐 프레임에 자동 요청 규칙을 적용한다(틱과 읽기에서 호출)."""
        with self._lock:
            due = self._due_locked() if self._playing else []
        for scene in due:
            self.requests.auto_from_scene(scene)

    def zone_scene(self, zone_id: str) -> Scene | None:
        """구역에 보여 줄 장면: 재생 중이면 현재 프레임, 아니면 선택된 장면이 이 구역의 것일 때."""
        self.sync_playback()
        with self._lock:
            play = self._playing.get(zone_id)
            if play is not None and self.bundle is not None:
                pb = self.bundle.playbacks[zone_id]
                return self.bundle.scenes[pb.sceneIds[self._frame_locked(zone_id, play)]]
            if self.bundle is None or self._scene_id is None:
                return None
            scene = self.bundle.scenes[self._scene_id]
            return scene if scene.zoneId == zone_id else None

    def playback_status(self) -> list[dict[str, Any]]:
        self.sync_playback()
        with self._lock:
            if self.bundle is None:
                return []
            out = []
            for zone_id, pb in self.bundle.playbacks.items():
                play = self._playing.get(zone_id)
                frame = self._frame_locked(zone_id, play) if play else None
                out.append(
                    {
                        "zoneId": zone_id,
                        "intervalSeconds": pb.intervalSeconds,
                        "frames": len(pb.sceneIds),
                        "running": play is not None,
                        "loop": play.loop if play else None,
                        "frameIndex": frame,
                        "sceneId": pb.sceneIds[frame] if frame is not None else None,
                        "startedAt": iso(play.started) if play else None,
                    }
                )
            return out

    def control_playback(self, zone_id: str, action: str, loop: bool) -> dict[str, Any]:
        with self._lock:
            if self.bundle is None or zone_id not in self.bundle.playbacks:
                raise ApiError(404, "PLAYBACK_NOT_FOUND", f"no playback for zone: {zone_id}")
            if action == "start":
                self._playing[zone_id] = _Play(self.clock(), loop)
            else:
                self._playing.pop(zone_id, None)
        if action == "start":
            self.requests.unblock_auto(zone_id)
        self.sync_playback()  # 시작 즉시 프레임 0에 요청 규칙 적용
        return next(e for e in self.playback_status() if e["zoneId"] == zone_id)

    def apply_analysis(self, scene_id: str, rip: RipGroup, people: PeopleGroup) -> Scene:
        """AI 서버의 실시간 결과로 장면의 탐지와 판정을 교체하고, 조건이 맞으면 요청을 만든다."""
        with self._lock:
            if self.bundle is None or scene_id not in self.bundle.scenes:
                raise ApiError(404, "SCENE_NOT_FOUND", f"unknown sceneId: {scene_id}")
            scene = self.bundle.scenes[scene_id].model_copy(
                update={
                    "rip": rip,
                    "people": people,
                    "assessment": compute_assessment(rip, people),
                }
            )
            self.bundle.scenes[scene_id] = scene
        self.requests.auto_from_scene(scene)
        return scene

    def select_scene(self, scene_id: str) -> Scene:
        with self._lock:
            if self.bundle is None or scene_id not in self.bundle.scenes:
                raise ApiError(404, "SCENE_NOT_FOUND", f"unknown sceneId: {scene_id}")
            self._scene_id = scene_id
            scene = self.bundle.scenes[scene_id]
        self.requests.unblock_auto(scene.zoneId)
        self.requests.auto_from_scene(scene)  # state 락 밖: 요청 장부는 자체 락을 쓴다
        return scene
