"""확인 요청 상태기계: open → dispatched → acked → released (기획 검토 문서 2번).

통제(closure)와 완전히 분리되어 있다. 요청 전이는 closure를 바꾸지 않는다.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.ripeye.assessment import center, contains
from app.ripeye.bundle import Scene
from app.ripeye.errors import ApiError

MAX_REQUESTS = 500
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
    events: list[dict[str, Any]] = field(default_factory=list)
    recipients: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "requestId": self.request_id,
            "status": self.status,
            "stage": self.stage,
            "version": self.version,
        }

    def to_dict(self) -> dict[str, Any]:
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
            "events": [dict(e) for e in self.events],
            "recipients": [dict(r) for r in self.recipients],
        }


class RequestBook:
    def __init__(self, clock: Callable[[], datetime], iso: Callable[[datetime], str]) -> None:
        self._clock = clock
        self._iso = iso
        self._lock = threading.Lock()
        self._items: dict[str, Request] = {}
        self._counter = 0

    def _now(self) -> str:
        return self._iso(self._clock())

    # 조회 --------------------------------------------------------------
    def get(self, request_id: str) -> dict[str, Any]:
        with self._lock:
            return self._find(request_id).to_dict()

    def all(self, zone_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [
                r.to_dict() for r in self._items.values() if zone_id is None or r.zone_id == zone_id
            ]

    def summary(self, zone_id: str) -> dict[str, Any] | None:
        """구역의 가장 최근 미해제 요청 요약. 없으면 None."""
        with self._lock:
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
            return self._create_locked(zone_id, kind, actor).to_dict()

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
        """확인 우선 판정 + 박스 안 입수자가 3초 이상(없으면 충족으로 간주) 머물면 요청 생성."""
        if scene.assessment != "REVIEW_FIRST":
            return None
        boxes = [r.bbox for r in scene.rip.detections]
        qualifies = any(
            p.inWater is True
            and any(contains(b, center(p.bbox)) for b in boxes)
            and (p.dwellSeconds is None or p.dwellSeconds >= DWELL_MIN_SECONDS)
            for p in scene.people.detections
        )
        if not qualifies:
            return None
        with self._lock:
            try:
                return self._create_locked(scene.zoneId, "person_in_rip", "system").request_id
            except ApiError:
                return None  # 같은 구역에 이미 미해제 요청이 있음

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
            req = self._find(request_id)
            self._transition_locked(req, action, expected_version, actor)
            if action == "dispatch":
                self._add_recipients(req, recipients or [])
            return req.to_dict()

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

    # 수신자·인박스 -----------------------------------------------------
    def _add_recipients(self, req: Request, plan: list[tuple[int, str, str]]) -> None:
        """호출 시 단계별 수신자를 만든다. 1단계는 바로 전달(sent), 나머지는 대기(queued)."""
        now = self._now()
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
            req = self._find(request_id)
            mine = self._recipient(req, responder_id)
            if req.status == "acked":
                return req.to_dict()
            self._transition_locked(req, "ack", expected_version, responder_id)
            mine["state"], mine["ackedAt"] = "acked", req.acked_at
            return req.to_dict()

    def release_by(
        self, request_id: str, responder_id: str, expected_version: int | None
    ) -> dict[str, Any]:
        """해제는 확인한 담당자만 한다."""
        with self._lock:
            req = self._find(request_id)
            if req.acked_by is not None and req.acked_by != responder_id:
                raise ApiError(403, "FORBIDDEN", "only the acknowledging responder can release")
            self._transition_locked(req, "release", expected_version, responder_id)
            return req.to_dict()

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
        elif action == "ack":
            req.acked_at, req.acked_by = now, actor
        else:
            req.released_at = now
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
