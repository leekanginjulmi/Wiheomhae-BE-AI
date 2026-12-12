from functools import lru_cache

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
    # 웹 빌드 폴더(명세 §8). 없으면 정적 서빙만 건너뛴다.
    ripeye_web_dir: str = "ripeye/web/dist"


@lru_cache
def get_settings() -> Settings:
    return Settings()
