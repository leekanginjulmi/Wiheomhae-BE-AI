from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "JULMI-BE-AI"
    environment: str = "local"
    debug: bool = False
    database_url: str = "postgresql+psycopg://julmi:julmi@localhost:5432/julmi"

    # 파도눈(RipEye) 시연 API
    ripeye_admin_token: str | None = None
    ripeye_bundle_path: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
