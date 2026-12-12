from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Wiheomhae-BE-AI"
    environment: str = "local"
    debug: bool = False
    database_url: str = "postgresql+psycopg://wiheomhae:wiheomhae@localhost:5432/wiheomhae"

    # 파도눈(RipEye) 시연 API
    ripeye_admin_token: str | None = None
    ripeye_bundle_path: str | None = None
    # 담당자 단말(호출 확인·해제)용 공용 토큰과 명단. 관리자 토큰과는 별개다.
    ripeye_responder_token: str | None = None
    ripeye_roster_path: str | None = None
    ripeye_calibration_path: str | None = None
    # 호출 후 확인이 없을 때 다음 단계로 넘기기까지의 초(구역 담당 → 인접 조장 → 통제소)
    ripeye_escalation_seconds: float = Field(default=20.0, gt=0, le=86400)
    # AI 서버(실시간 분석). 비우면 연결하지 않고 번들 결과만 쓴다.
    ripeye_ai_base_url: str | None = None
    ripeye_ai_api_key: str | None = None
    ripeye_ai_timeout_seconds: float = Field(default=3.0, gt=0)
    # 웹 빌드 폴더(명세 §8). 없으면 정적 서빙만 건너뛴다.
    ripeye_web_dir: str = "ripeye/web/dist"


@lru_cache
def get_settings() -> Settings:
    return Settings()
