import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import health
from app.config import get_settings
from app.ripeye import router as ripeye_router
from app.ripeye import web as ripeye_web
from app.ripeye.ai_client import AiClient
from app.ripeye.bundle import load_bundle
from app.ripeye.errors import register_error_handlers
from app.ripeye.geo import load_calibration
from app.ripeye.roster import load_roster
from app.ripeye.state import RipeyeState

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ripeye")


async def _escalation_ticker(state: RipeyeState) -> None:
    """1초마다 에스컬레이션을 계산한다(요청별 타이머 없음). 읽기·쓰기에서도 같은 계산을 한다."""
    while True:
        await asyncio.sleep(1)
        try:
            state.requests.tick()
            state.sync_playback()
        except Exception:  # 틱 실패가 서버를 멈추게 하지 않는다
            log.exception("escalation tick failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.ripeye_admin_token:
        log.error("RIPEYE_ADMIN_TOKEN is not set: all admin endpoints will return 401")
    if not settings.ripeye_responder_token:
        log.error("RIPEYE_RESPONDER_TOKEN is not set: responder endpoints will return 401")
    weak = {"change-me", "change-me-too", "changeme", "admin", "password", "test"}
    for name, value in (
        ("RIPEYE_ADMIN_TOKEN", settings.ripeye_admin_token),
        ("RIPEYE_RESPONDER_TOKEN", settings.ripeye_responder_token),
    ):
        if value and value.lower() in weak:
            log.error("%s uses a well-known placeholder value: replace it", name)
    if (
        settings.ripeye_responder_token
        and settings.ripeye_responder_token == settings.ripeye_admin_token
    ):
        log.error(
            "RIPEYE_RESPONDER_TOKEN equals RIPEYE_ADMIN_TOKEN: "
            "the shared responder token is disabled until they differ"
        )
    workers = os.environ.get("WEB_CONCURRENCY", "1")
    if workers != "1":
        log.warning(
            "WEB_CONCURRENCY=%s: 상태가 메모리에 있어 워커는 1개여야 합니다 (명세 §1)", workers
        )
    # 번들은 시작 시 1회만 로드하고 실행 중 교체하지 않는다 (명세 §4).
    app.state.ripeye = RipeyeState(
        load_bundle(settings.ripeye_bundle_path),
        roster=load_roster(settings.ripeye_roster_path),
        escalation_seconds=settings.ripeye_escalation_seconds,
        calibration=load_calibration(settings.ripeye_calibration_path),
    )
    app.state.ai_client = (
        AiClient(
            settings.ripeye_ai_base_url,
            settings.ripeye_ai_api_key,
            settings.ripeye_ai_timeout_seconds,
        )
        if settings.ripeye_ai_base_url
        else None
    )
    if app.state.ai_client is None:
        log.info("RIPEYE_AI_BASE_URL is not set: AI 서버 연결 없이 번들 결과만 사용")
    web_dir = Path(settings.ripeye_web_dir).resolve()
    if web_dir.is_dir():
        app.state.web_dir = web_dir
        log.info("serving web build: %s", web_dir)
    else:
        app.state.web_dir = None
        log.warning("web build not found (%s): /demo/*.html is disabled", web_dir)
    ripeye_router.auth_log.reset()
    ticker = asyncio.create_task(_escalation_ticker(app.state.ripeye))
    try:
        yield
    finally:
        ticker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ticker
    ripeye_router.auth_log.flush(logging.getLogger("ripeye.api"))


settings = get_settings()

app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
register_error_handlers(app)

SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
)


class SecurityHeadersMiddleware:
    """순수 ASGI 미들웨어: 응답 시작 때 보안 헤더를 덧붙인다(BaseHTTPMiddleware보다 가볍다)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in SECURITY_HEADERS if k not in present]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SecurityHeadersMiddleware)
app.include_router(health.router)
app.include_router(ripeye_router.router)
# 정적 화면은 API 경로 뒤에 등록해 /demo/api/*, /demo/health가 우선하도록 한다.
app.include_router(ripeye_web.router)
