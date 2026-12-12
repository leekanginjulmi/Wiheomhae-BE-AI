import logging
import mimetypes
import secrets
import unicodedata
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import FileResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
)

from app.config import get_settings
from app.ripeye import admin_view
from app.ripeye.ai_client import AiClient, AiUnavailable
from app.ripeye.errors import ApiError
from app.ripeye.logthrottle import WindowThrottle
from app.ripeye.state import ZONES, RipeyeState, iso

log = logging.getLogger("ripeye.api")
# 무인증 요청이 몰려도 401 로그가 요청 수만큼 늘지 않게 한다(60초당 5건 + 요약).
auth_log = WindowThrottle(limit=5, window_s=60.0)

NO_STORE = {"Cache-Control": "no-store"}
# 제어(Cc)·서식(Cf)·미할당(Cn)·사용자정의(Co)·서러게이트(Cs) 문자와 줄·문단 구분자(Zl, Zp)
_FORBIDDEN_CATEGORIES = {"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"}


def get_state(request: Request) -> RipeyeState:
    return request.app.state.ripeye


def require_admin(authorization: Annotated[str | None, Header()] = None) -> None:
    """인증은 본문 검증·상태 확인보다 먼저 수행된다 (명세 §1.1)."""
    token = get_settings().ripeye_admin_token
    scheme, _, supplied = (authorization or "").partition(" ")
    if (
        not token
        or scheme.lower() != "bearer"
        or not supplied
        or not secrets.compare_digest(supplied.encode(), token.encode())
    ):
        auth_log.warning(log, "401 admin auth failed", "401 admin auth failed")
        raise ApiError(401, "UNAUTHORIZED", "missing or invalid admin token")


def require_responder(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_responder_id: Annotated[str | None, Header()] = None,
) -> str:
    """담당자 인증: Bearer 토큰 + X-Responder-Id. 관리자 토큰으로는 통과하지 못한다."""
    state: RipeyeState = request.app.state.ripeye
    shared = get_settings().ripeye_responder_token
    if shared and shared == get_settings().ripeye_admin_token:
        shared = None  # 관리자 토큰과 같은 값은 담당자 인증에 쓰지 않는다
    scheme, _, supplied = (authorization or "").partition(" ")
    responder = state.roster.responders.get(x_responder_id or "") if state.roster else None
    expected = (responder.token if responder and responder.token else None) or shared
    ok = bool(
        expected
        and supplied
        and scheme.lower() == "bearer"
        and secrets.compare_digest(supplied.encode(), expected.encode())
    )
    if not ok:
        auth_log.warning(log, "401 responder auth failed", "401 responder auth failed")
        raise ApiError(401, "UNAUTHORIZED", "missing or invalid responder token")
    if responder is None:
        raise ApiError(404, "RESPONDER_NOT_FOUND", "unknown X-Responder-Id")
    return responder.id


Responder = Annotated[str, Depends(require_responder)]


def get_zone(zone_id: str) -> str:
    if zone_id not in ZONES:
        raise ApiError(404, "ZONE_NOT_FOUND", f"unknown zone: {zone_id}")
    return zone_id


State = Annotated[RipeyeState, Depends(get_state)]
Admin = Depends(require_admin)

router = APIRouter(prefix="/demo")


class SceneSelect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sceneId: StrictStr = Field(min_length=1)


class ClosureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["PUBLISH", "LIFT"]
    # bool/float/문자열 변환을 막아 true·0.0·"0"이 정수로 통과하지 않게 한다.
    expectedVersion: StrictInt = Field(ge=0)


class RequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zoneId: StrictStr
    kind: Literal["person_in_rip", "person_swept"]


class VersionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: StrictInt = Field(ge=0)


@router.head("/health", include_in_schema=False)
@router.get("/health")
def health(state: State) -> dict[str, str]:
    return {"status": "ok", "instanceId": state.instance_id, "startedAt": state.started_at}


@router.head("/api/public/zones/{zone_id}", include_in_schema=False)
@router.get("/api/public/zones/{zone_id}")
def public_zone(
    zone: Annotated[str, Depends(get_zone)], state: State, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return state.public(zone)


@router.get("/api/admin/scene", dependencies=[Admin])
def get_scene(state: State) -> dict[str, Any]:
    scene = state.current_scene()
    return {"scene": scene.model_dump() if scene else None}


@router.post("/api/admin/scene", dependencies=[Admin])
def select_scene(body: SceneSelect, state: State) -> dict[str, Any]:
    return {"scene": state.select_scene(body.sceneId).model_dump()}


class PlaybackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zoneId: StrictStr
    action: Literal["start", "stop"]
    loop: StrictBool = True


@router.get("/api/admin/playback", dependencies=[Admin])
def get_playback(state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"playbacks": state.playback_status()}


@router.post("/api/admin/playback", dependencies=[Admin])
def control_playback(body: PlaybackBody, state: State, response: Response) -> dict[str, Any]:
    """start는 처음 프레임부터 다시 시작한다. loop=false면 마지막 프레임에서 멈춘다."""
    response.headers["Cache-Control"] = "no-store"
    result = state.control_playback(body.zoneId, body.action, body.loop)
    log.info("playback zone=%s action=%s", body.zoneId, body.action)
    return result


@router.get("/api/admin/calibration", dependencies=[Admin])
def get_calibration(state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    cal = state.calibration
    return {"zones": cal.listing() if cal is not None else []}


def get_ai(request: Request) -> AiClient | None:
    return getattr(request.app.state, "ai_client", None)


@router.get("/api/admin/ai/health", dependencies=[Admin])
def ai_health(request: Request, response: Response) -> dict[str, Any]:
    response.headers.update(NO_STORE)
    client = get_ai(request)
    if client is None:
        return {"configured": False, "reachable": False, "latencyMs": None}
    try:
        return {"configured": True, "reachable": True, "latencyMs": round(client.health(), 1)}
    except AiUnavailable as e:
        log.warning("ai health failed: %s", e)
        return {"configured": True, "reachable": False, "latencyMs": None}


@router.post("/api/admin/scene/analyze", dependencies=[Admin])
def analyze_scene(request: Request, state: State, response: Response) -> dict[str, Any]:
    """선택된 장면의 이미지를 AI 서버로 보내 탐지·판정을 실시간 결과로 바꾼다.

    실패하면 502이고 기존 장면 데이터는 그대로 둔다.
    """
    response.headers.update(NO_STORE)
    client = get_ai(request)
    if client is None:
        raise ApiError(503, "AI_NOT_CONFIGURED", "RIPEYE_AI_BASE_URL is not set")
    scene = state.current_scene()
    if scene is None:
        raise ApiError(409, "NO_SCENE_SELECTED", "select a scene first")
    path = state.bundle.media.get(scene.mediaPath) if state.bundle and scene.mediaPath else None
    if path is None:
        raise ApiError(409, "NO_SCENE_IMAGE", "the selected scene has no image")
    try:
        rip, people = client.analyze(path.read_bytes(), path.name, scene.sceneId, scene.cameraId)
    except AiUnavailable as e:
        log.warning("ai analyze failed scene=%s: %s", scene.sceneId, e)
        raise ApiError(502, "AI_UNAVAILABLE", str(e)) from e
    updated = state.apply_analysis(scene.sceneId, rip, people)
    log.info("ai analyzed scene=%s assessment=%s", scene.sceneId, updated.assessment)
    return {"scene": updated.model_dump(), "analyzedAt": iso(state.clock())}


@router.get("/api/admin/zones", dependencies=[Admin])
def admin_zones(state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return admin_view.snapshot(state)


@router.get("/api/admin/zones/{zone_id}", dependencies=[Admin])
def admin_zone(
    zone: Annotated[str, Depends(get_zone)], state: State, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return admin_view.detail(state, zone)


@router.post("/api/admin/requests", dependencies=[Admin], status_code=201)
def create_request(body: RequestCreate, state: State, response: Response) -> dict[str, Any]:
    get_zone(body.zoneId)
    response.headers["Cache-Control"] = "no-store"
    created = state.requests.create(body.zoneId, body.kind, "admin")
    log.info("request %s created zone=%s kind=%s", created["requestId"], body.zoneId, body.kind)
    return created


@router.get("/api/admin/requests", dependencies=[Admin])
def list_requests(state: State, response: Response, zoneId: str | None = None) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"requests": state.requests.all(zoneId), "serverNow": iso(state.clock())}


@router.get("/api/admin/requests/{request_id}", dependencies=[Admin])
def get_request(request_id: str, state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return state.requests.get(request_id)


@router.post("/api/admin/requests/{request_id}/dispatch", dependencies=[Admin])
def dispatch_request(
    request_id: str, body: VersionBody, state: State, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        zone = state.requests.get(request_id)["zoneId"]
        plan = (
            [(stage, r.id, r.role) for stage, r in state.roster.plan(zone)] if state.roster else []
        )
        result = state.requests.transition(
            request_id, "dispatch", body.expectedVersion, "admin", recipients=plan
        )
    except ApiError as e:
        if e.status_code == 409:
            log.warning("409 request=%s dispatch: %s", request_id, e.detail)
        raise
    log.info("request %s dispatched", request_id)
    return result


class DutyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    onDuty: StrictBool


@router.get("/api/admin/responders", dependencies=[Admin])
def list_responders(state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    if state.roster is None:
        return {"responders": [], "dutyByZone": {}, "controlCenter": {"onDuty": 0, "total": 0}}
    return state.roster.overview()


@router.post("/api/admin/responders/{responder_id}/duty", dependencies=[Admin])
def set_duty(responder_id: str, body: DutyBody, state: State, response: Response) -> dict[str, Any]:
    """변경은 이후 호출부터 반영되고, 이미 호출된 요청의 수신자는 바꾸지 않는다."""
    response.headers["Cache-Control"] = "no-store"
    try:
        if state.roster is None:
            raise KeyError(responder_id)
        responder, changed = state.roster.set_duty(responder_id, body.onDuty)
    except KeyError:
        raise ApiError(404, "RESPONDER_NOT_FOUND", f"unknown responder: {responder_id}") from None
    if changed:
        log.info("duty %s: %s -> %s", responder_id, not body.onDuty, body.onDuty)
    return responder.model_dump(exclude={"token"})


class AdminReleaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: StrictInt = Field(ge=0)
    reason: StrictStr = Field(min_length=1, max_length=200)

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        # 줄바꿈·NUL 같은 제어 문자는 로그 줄을 위조할 수 있어 거부한다.
        if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in v):
            raise ValueError("reason must not contain control characters")
        if not v.strip():
            raise ValueError("reason must not be blank")
        return v.strip()


@router.post("/api/admin/requests/{request_id}/release", dependencies=[Admin])
def admin_release_request(
    request_id: str, body: AdminReleaseBody, state: State, response: Response
) -> dict[str, Any]:
    """관리자 강제 종료(미확인으로 구역이 막힌 요청 정리). 통제(closure)는 바꾸지 않는다.

    현장 조치 완료와 구분되도록 응답에 releaseKind=admin_override, releasedBy=admin,
    releaseReason을 남긴다.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        result = state.requests.force_release(request_id, body.expectedVersion, body.reason)
    except ApiError as e:
        if e.status_code == 409:
            log.warning("409 request=%s admin release: %s", request_id, e.detail)
        raise
    log.warning("request %s released by admin override: %s", request_id, body.reason)
    return result


@router.get("/api/admin/media/{filename}", dependencies=[Admin])
def get_media(filename: str, state: State) -> FileResponse:
    # 허용 목록의 키로만 조회하며 파일시스템 경로로 해석하지 않는다 (명세 §3.5).
    path = state.bundle.media.get(filename) if state.bundle else None
    if path is None:
        raise ApiError(404, "MEDIA_NOT_FOUND", "no such media")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, headers=NO_STORE)


@router.post("/api/admin/zones/{zone_id}/closure", dependencies=[Admin])
def closure(
    zone: Annotated[str, Depends(get_zone)],
    body: ClosureRequest,
    state: State,
    response: Response,
) -> dict[str, Any]:
    try:
        result = state.apply_closure(zone, body.action, body.expectedVersion)
    except ApiError as e:
        if e.status_code == 409:
            log.warning("409 zone=%s action=%s: %s", zone, body.action, e.detail)
        raise
    log.info("closure zone=%s action=%s -> v%d", zone, body.action, result["closure"]["version"])
    response.headers["Cache-Control"] = "no-store"
    return result


# 담당자 단말 ------------------------------------------------------------
@router.get("/api/responder/inbox")
def responder_inbox(responder: Responder, state: State, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "responderId": responder,
        "serverNow": iso(state.clock()),
        "requests": state.requests.inbox(responder),
    }


class OptionalVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: StrictInt | None = Field(default=None, ge=0)


@router.post("/api/responder/requests/{request_id}/ack")
def responder_ack(
    request_id: str,
    responder: Responder,
    state: State,
    response: Response,
    body: OptionalVersion | None = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    version = body.expectedVersion if body else None
    result = state.requests.ack_by(request_id, responder, version)
    log.info("request %s ack by %s", request_id, result["ackedBy"])
    return result


@router.post("/api/responder/requests/{request_id}/release")
def responder_release(
    request_id: str,
    responder: Responder,
    state: State,
    response: Response,
    body: OptionalVersion | None = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    version = body.expectedVersion if body else None
    result = state.requests.release_by(request_id, responder, version)
    log.info("request %s released by %s", request_id, responder)
    return result


@router.post("/api/responder/zones/{zone_id}/closure")
def responder_closure(
    zone: Annotated[str, Depends(get_zone)],
    body: ClosureRequest,
    responder: Responder,
    state: State,
    response: Response,
) -> dict[str, Any]:
    """담당자가 통제를 게시·해제한다. 규칙은 관리자 API와 같고 기록에 담당자 id를 남긴다.

    근무 중이면서 그 구역의 호출 대상(구역 근무자, 인접 조장, 통제소)인 담당자만 할 수 있다.
    """
    eligible = {r.id for _, r in state.roster.plan(zone)} if state.roster else set()
    if responder not in eligible:
        log.warning("403 closure zone=%s by %s: not on duty or not in zone plan", zone, responder)
        raise ApiError(403, "FORBIDDEN", "not an on-duty responder for this zone")
    try:
        result = state.apply_closure(zone, body.action, body.expectedVersion)
    except ApiError as e:
        if e.status_code == 409:
            log.warning("409 zone=%s action=%s by %s: %s", zone, body.action, responder, e.detail)
        raise
    log.info(
        "closure zone=%s action=%s by %s -> v%d",
        zone,
        body.action,
        responder,
        result["closure"]["version"],
    )
    response.headers["Cache-Control"] = "no-store"
    return result
