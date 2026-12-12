import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.config import get_settings
from app.ripeye import router as ripeye_router
from app.ripeye.bundle import load_bundle
from app.ripeye.errors import register_error_handlers
from app.ripeye.state import RipeyeState

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ripeye")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.ripeye_admin_token:
        log.error("RIPEYE_ADMIN_TOKEN is not set: all admin endpoints will return 401")
    # 번들은 시작 시 1회만 로드하고 실행 중 교체하지 않는다 (명세 §4).
    app.state.ripeye = RipeyeState(load_bundle(settings.ripeye_bundle_path))
    yield


settings = get_settings()

app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
register_error_handlers(app)
app.include_router(health.router)
app.include_router(ripeye_router.router)
