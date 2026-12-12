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
    # 웹 빌드 폴더(명세 §8). 없으면 정적 서빙만 건너뛴다.
    ripeye_web_dir: str = "ripeye/web/dist"


@lru_cache
def get_settings() -> Settings:
    return Settings()
