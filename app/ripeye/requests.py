"""확인 요청 상태기계: open → dispatched → acked → released (기획 검토 문서 2번).

통제(closure)와 완전히 분리되어 있다. 요청 전이는 closure를 바꾸지 않는다.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.ripeye.assessment import center, contains
from app.ripeye.bundle import Scene
from app.ripeye.errors import ApiError

MAX_REQUESTS = 500
MAX_STAGE = 3  # 1 구역 담당, 2 인접 구역 조장, 3 통제소
DWELL_MIN_SECONDS = 3.0

TRANSITIONS = {
    "dispatch": ("open", "dispatched"),
    "ack": ("dispatched", "acked"),
    "release": ("acked", "released"),
}


@dataclass
class Request:
    request_id: str
    zone_id: str
    kind: str
    created_at: str
    status: str = "open"
    stage: int = 0
    version: int = 0
    dispatched_at: str | None = None
    acked_at: str | None = None
    acked_by: str | None = None
    released_at: str | None = None
    released_by: str | None = None
    release_kind: str | None = None  # field_completed | admin_override
    release_reason: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    recipients: list[dict[str, Any]] = field(default_factory=list)
    stage_started: datetime | None = None
    acked_stage: int | None = None
    exhausted: bool = False

    def summary(self) -> dict[str, Any]:
        return {
            "requestId": self.request_id,
            "status": self.status,
            "stage": self.stage,
            "version": self.version,
        }

    def to_dict(
        self, iso: Callable[[datetime], str], seconds: float, now: datetime
    ) -> dict[str, Any]:
        waiting = self.status == "dispatched" and not self.exhausted and self.stage_started
        return {
            "requestId": self.request_id,
            "zoneId": self.zone_id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "version": self.version,
            "createdAt": self.created_at,
            "dispatchedAt": self.dispatched_at,
            "ackedAt": self.acked_at,
            "ackedBy": self.acked_by,
            "releasedAt": self.released_at,
            "releasedBy": self.released_by,
            "releaseKind": self.release_kind,
            "releaseReason": self.release_reason,
            "events": [dict(e) for e in self.events],
            "recipients": [dict(r) for r in self.recipients],
            "stageStartedAt": iso(self.stage_started) if self.stage_started else None,
            "stageDeadlineAt": (
                iso(self.stage_started + timedelta(seconds=seconds)) if waiting else None
            ),
            "escalationExhausted": self.exhausted,
            "ackedStage": self.acked_stage,
            "serverNow": iso(now),
        }


class RequestBook:
    def __init__(
        self,
        clock: Callable[[], datetime],
        iso: Callable[[datetime], str],
        escalation_seconds: float = 20.0,
    ) -> None:
        self._clock = clock
        self._iso = iso
        self.escalation_seconds = escalation_seconds
        self._lock = threading.Lock()
        self._items: dict[str, Request] = {}
        self._counter = 0
        # 관리자가 강제 해제한 구역: 재생·장면을 새로 시작하기 전까지 자동 요청을 만들지 않는다.
        self._auto_blocked: set[str] = set()

    def _now(self) -> str:
        return self._iso(self._clock())

    def _dict(self, req: Request) -> dict[str, Any]:
        return req.to_dict(self._iso, self.escalation_seconds, self._clock())

    # 조회 --------------------------------------------------------------
    def get(self, request_id: str) -> dict[str, Any]:
        with self._lock:
            self._advance_all_locked()
            return self._dict(self._find(request_id))

    def all(self, zone_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            self._advance_all_locked()
            return [
                self._dict(r)
                for r in self._items.values()
                if zone_id is None or r.zone_id == zone_id
            ]

    def summary(self, zone_id: str) -> dict[str, Any] | None:
        """구역의 가장 최근 미해제 요청 요약. 없으면 None."""
        with self._lock:
            self._advance_all_locked()
            active = [
                r for r in self._items.values() if r.zone_id == zone_id and r.status != "released"
            ]
            return active[-1].summary() if active else None

    def _find(self, request_id: str) -> Request:
        req = self._items.get(request_id)
        if req is None:
            raise ApiError(404, "REQUEST_NOT_FOUND", f"unknown requestId: {request_id}")
        return req

    # 생성 --------------------------------------------------------------
    def create(self, zone_id: str, kind: str, actor: str) -> dict[str, Any]:
        with self._lock:
            return self._dict(self._create_locked(zone_id, kind, actor))

    def _create_locked(self, zone_id: str, kind: str, actor: str) -> Request:
        for r in self._items.values():
            if r.zone_id == zone_id and r.kind == kind and r.status != "released":
                raise ApiError(
                    409,
                    "DUPLICATE_REQUEST",
                    f"zone {zone_id} already has an unreleased {kind} request",
                    existingRequestId=r.request_id,
                    currentVersion=r.version,
                    currentStatus=r.status,
                )
        self._counter += 1
        req = Request(f"R-{self._counter:04d}", zone_id, kind, self._now())
        self._event(req, None, "open", actor)
        self._items[req.request_id] = req
        self._evict_locked()
        return req

    def _evict_locked(self) -> None:
        # 메모리 상한: 가장 오래된 released부터 제거한다.
        while len(self._items) > MAX_REQUESTS:
            victim = next((k for k, r in self._items.items() if r.status == "released"), None)
            if victim is None:
                return
            del self._items[victim]

    def auto_from_scene(self, scene: Scene) -> str | None:
        """확인 우선 판정 + 박스 안 입수자가 3초 이상 머물면 요청 생성(체류시간이 없으면 미충족)."""
        if scene.assessment != "REVIEW_FIRST":
            return None
        with self._lock:
            if scene.zoneId in self._auto_blocked:
                return None
        boxes = [r.bbox for r in scene.rip.detections]
        qualifies = any(
            p.inWater is True
            and any(contains(b, center(p.bbox)) for b in boxes)
            and p.dwellSeconds is not None
            and p.dwellSeconds >= DWELL_MIN_SECONDS
            for p in scene.people.detections
        )
        if not qualifies:
            return None
        with self._lock:
            try:
                return self._create_locked(scene.zoneId, "person_in_rip", "system").request_id
            except ApiError:
                return None  # 같은 구역에 이미 미해제 요청이 있음

    def unblock_auto(self, zone_id: str) -> None:
        """재생을 다시 시작하거나 장면을 새로 선택하면 자동 요청을 다시 허용한다."""
        with self._lock:
            self._auto_blocked.discard(zone_id)

    # 전이 --------------------------------------------------------------
    def transition(
        self,
        request_id: str,
        action: str,
        expected_version: int | None,
        actor: str,
        recipients: list[tuple[int, str, str]] | None = None,
    ) -> dict[str, Any]:
        """recipients: dispatch 때만 쓰는 (단계, 담당자 id, 역할) 목록."""
        with self._lock:
            self._advance_all_locked()
            req = self._find(request_id)
            self._transition_locked(req, action, expected_version, actor)
            if action == "dispatch":
                self._add_recipients(req, recipients or [])
            return self._dict(req)

    def _transition_locked(
        self, req: Request, action: str, expected_version: int | None, actor: str
    ) -> None:
        if expected_version is not None and expected_version != req.version:
            raise self._conflict(
                req, f"expectedVersion {expected_version} != current {req.version}"
            )
        frm, to = TRANSITIONS[action]
        if req.status != frm:
            raise self._conflict(req, f"{action} not allowed from {req.status}")
        self._apply(req, action, to, actor)

    # 에스컬레이션 ------------------------------------------------------
    def tick(self) -> int:
        """시간이 지난 요청의 단계를 올린다. 읽기·쓰기 때도 같은 계산을 하므로 틱은 보조다."""
        with self._lock:
            return self._advance_all_locked()

    def _advance_all_locked(self) -> int:
        now = self._clock()
        return sum(self._advance_locked(r, now) for r in self._items.values())

    def _advance_locked(self, req: Request, now: datetime) -> int:
        """단계 길이마다 1→2→3으로 올리고, 3단계도 넘기면 소진으로 기록한다. 전이 수를 돌려준다."""
        if req.status != "dispatched" or req.exhausted or req.stage_started is None:
            return 0
        step = timedelta(seconds=self.escalation_seconds)
        moved = 0
        while now - req.stage_started >= step:
            req.stage_started += (
                step  # 실제 읽은 시각이 아니라 논리 시각으로 올려 결정적으로 만든다
            )
            moved += 1
            if req.stage < MAX_STAGE:
                req.stage += 1
                for r in req.recipients:
                    if r["stage"] == req.stage and r["state"] == "queued":
                        r["state"], r["sentAt"] = "sent", self._iso(req.stage_started)
                self._note(req, f"escalated to stage {req.stage}", req.stage_started)
            else:
                req.exhausted = True
                self._note(req, "escalation exhausted", req.stage_started)
                break
        return moved

    def _note(self, req: Request, note: str, at: datetime) -> None:
        req.events.append(
            {
                "at": self._iso(at),
                "requestId": req.request_id,
                "from": req.status,
                "to": req.status,
                "actor": "system",
                "stage": req.stage,
                "note": note,
            }
        )

    def force_release(
        self, request_id: str, expected_version: int | None, reason: str
    ) -> dict[str, Any]:
        """관리자 강제 종료. 아무도 확인하지 않은 요청이 구역을 영구히 막지 않게 한다."""
        with self._lock:
            self._advance_all_locked()
            req = self._find(request_id)
            if expected_version is not None and expected_version != req.version:
                raise self._conflict(
                    req, f"expectedVersion {expected_version} != current {req.version}"
                )
            if req.status == "released":
                raise self._conflict(req, "already released")
            previous = req.status
            req.released_at = self._now()
            req.released_by, req.release_kind, req.release_reason = (
                "admin",
                "admin_override",
                reason,
            )
            req.version += 1
            req.status = "released"
            self._auto_blocked.add(req.zone_id)
            req.events.append(
                {
                    "at": req.released_at,
                    "requestId": req.request_id,
                    "from": previous,
                    "to": "released",
                    "actor": "admin",
                    "stage": req.stage,
                    "note": f"released by admin override: {reason}",
                    "reason": reason,
                }
            )
            return self._dict(req)

    # 수신자·인박스 -----------------------------------------------------
    def _add_recipients(self, req: Request, plan: list[tuple[int, str, str]]) -> None:
        """호출 시 단계별 수신자를 만든다. 1단계는 바로 전달(sent), 나머지는 대기(queued)."""
        now = self._now()
        if plan:
            # 근무자·인접 조장이 없는 구역(레거시 A·B)은 수신자가 있는 첫 단계로 바로 간다.
            first = min(stage for stage, _, _ in plan)
            if first > req.stage:
                req.stage = first
                req.events[-1]["stage"] = first
        for stage, responder_id, role in plan:
            active = stage <= req.stage
            req.recipients.append(
                {
                    "responderId": responder_id,
                    "role": role,
                    "stage": stage,
                    "state": "sent" if active else "queued",
                    "sentAt": now if active else None,
                    "receivedAt": None,
                    "ackedAt": None,
                }
            )

    def inbox(self, responder_id: str) -> list[dict[str, Any]]:
        """본인에게 전달된(sent 이상) 요청. 처음 조회하면 sent → received."""
        now = self._now()
        out: list[dict[str, Any]] = []
        with self._lock:
            self._advance_all_locked()
            for req in self._items.values():
                mine = next(
                    (
                        r
                        for r in req.recipients
                        if r["responderId"] == responder_id and r["state"] != "queued"
                    ),
                    None,
                )
                if mine is None:
                    continue
                if mine["state"] == "sent":
                    mine["state"], mine["receivedAt"] = "received", now
                item = req.summary()
                item.update(
                    zoneId=req.zone_id,
                    kind=req.kind,
                    ackedBy=req.acked_by,
                    dispatchedAt=req.dispatched_at,
                    recipientState=mine["state"],
                    receivedAt=mine["receivedAt"],
                    stageOfRecipient=mine["stage"],
                )
                out.append(item)
        return out

    def ack_by(
        self, request_id: str, responder_id: str, expected_version: int | None
    ) -> dict[str, Any]:
        """수신자만 확인할 수 있다. 이미 확인된 요청은 최초 확인자를 유지하고 200(멱등)."""
        with self._lock:
            self._advance_all_locked()
            req = self._find(request_id)
            mine = self._recipient(req, responder_id)
            if req.status == "acked":
                return self._dict(req)
            self._transition_locked(req, "ack", expected_version, responder_id)
            mine["state"], mine["ackedAt"] = "acked", req.acked_at
            return self._dict(req)

    def release_by(
        self, request_id: str, responder_id: str, expected_version: int | None
    ) -> dict[str, Any]:
        """해제는 확인한 담당자만 한다."""
        with self._lock:
            self._advance_all_locked()
            req = self._find(request_id)
            if req.acked_by is not None and req.acked_by != responder_id:
                raise ApiError(403, "FORBIDDEN", "only the acknowledging responder can release")
            self._transition_locked(req, "release", expected_version, responder_id)
            return self._dict(req)

    @staticmethod
    def _recipient(req: Request, responder_id: str) -> dict[str, Any]:
        for r in req.recipients:
            if r["responderId"] == responder_id and r["state"] != "queued":
                return r
        raise ApiError(403, "FORBIDDEN", "not a recipient of this request")

    def _apply(self, req: Request, action: str, to: str, actor: str) -> None:
        now = self._now()
        if action == "dispatch":
            req.dispatched_at, req.stage = now, 1
            req.stage_started = self._clock()
        elif action == "ack":
            req.acked_at, req.acked_by = now, actor
            req.acked_stage = req.stage
        else:
            req.released_at = now
            req.released_by, req.release_kind = actor, "field_completed"
        req.version += 1
        self._event(req, req.status, to, actor)
        req.status = to

    def _event(self, req: Request, frm: str | None, to: str, actor: str) -> None:
        req.events.append(
            {
                "at": self._now(),
                "requestId": req.request_id,
                "from": frm,
                "to": to,
                "actor": actor,
                "stage": req.stage,
            }
        )

    @staticmethod
    def _conflict(req: Request, detail: str) -> ApiError:
        return ApiError(
            409,
            "VERSION_CONFLICT",
            detail,
            currentVersion=req.version,
            currentStatus=req.status,
        )
