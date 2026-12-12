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
    # 담당자 명단. 담당자 인증은 로그인 JWT만 쓴다(공용 토큰 없음).
    ripeye_roster_path: str | None = None
    # 담당자 로그인(JWT). 비밀키가 없으면 담당자 API는 모두 401, 로그인은 503이다.
    ripeye_jwt_secret: str | None = None
    ripeye_jwt_ttl_seconds: int = Field(default=43200, gt=0)
    # 명단에 pinHash가 없는 담당자에게 적용하는 PIN 해시(선택). 해시는 hash_pin 도구로 만든다.
    ripeye_default_pin_hash: str | None = None
    ripeye_calibration_path: str | None = None
    # 호출 후 확인이 없을 때 다음 단계로 넘기기까지의 초(구역 담당 → 인접 조장 → 통제소)
    ripeye_escalation_seconds: float = Field(default=20.0, gt=0)
    # 웹 빌드 폴더(명세 §8). 없으면 정적 서빙만 건너뛴다.
    ripeye_web_dir: str = "ripeye/web/dist"


@lru_cache
def get_settings() -> Settings:
    return Settings()
