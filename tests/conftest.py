import pytest

from tests.auth_helpers import PIN_HASH, SECRET


@pytest.fixture(autouse=True)
def responder_auth_env(monkeypatch):
    """모든 테스트에서 담당자 로그인(JWT)이 켜진 환경을 기본으로 한다."""
    monkeypatch.setenv("RIPEYE_JWT_SECRET", SECRET)
    monkeypatch.setenv("RIPEYE_DEFAULT_PIN_HASH", PIN_HASH)
