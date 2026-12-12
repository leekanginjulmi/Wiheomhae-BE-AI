import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from app.api import health
from app.config import get_settings
from app.ripeye import auth
from app.ripeye import router as ripeye_router
from app.ripeye import web as ripeye_web
from app.ripeye.auth import LoginGuard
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
    if not settings.ripeye_jwt_secret:
        log.error(
            "RIPEYE_JWT_SECRET is not set: responder login returns 503 and responder APIs 401"
        )
    elif len(settings.ripeye_jwt_secret) < 32:
        log.warning("RIPEYE_JWT_SECRET is shorter than 32 characters")
    default_hash = settings.ripeye_default_pin_hash
    if default_hash and not auth.is_valid_pin_hash(default_hash):
        log.error(
            "RIPEYE_DEFAULT_PIN_HASH has an invalid format (use python -m app.ripeye.hash_pin)"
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
    app.state.login_guard = LoginGuard()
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
app.include_router(health.router)
app.include_router(ripeye_router.router)
# 정적 화면은 API 경로 뒤에 등록해 /demo/api/*, /demo/health가 우선하도록 한다.
app.include_router(ripeye_web.router)
