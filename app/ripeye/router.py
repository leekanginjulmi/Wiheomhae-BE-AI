import logging
import mimetypes
import secrets
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from app.config import get_settings
from app.ripeye import admin_view
from app.ripeye.errors import ApiError
from app.ripeye.logthrottle import WindowThrottle
from app.ripeye.state import ZONES, RipeyeState, iso

log = logging.getLogger("ripeye.api")
# 무인증 요청이 몰려도 401 로그가 요청 수만큼 늘지 않게 한다(60초당 5건 + 요약).
auth_log = WindowThrottle(limit=5, window_s=60.0)

NO_STORE = {"Cache-Control": "no-store"}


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
    return {"requests": state.requests.list(zoneId), "serverNow": iso(state.clock())}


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
        result = state.requests.transition(request_id, "dispatch", body.expectedVersion, "admin")
    except ApiError as e:
        if e.status_code == 409:
            log.warning("409 request=%s dispatch: %s", request_id, e.detail)
        raise
    log.info("request %s dispatched", request_id)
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
