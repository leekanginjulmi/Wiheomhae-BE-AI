"""담당자 로그인과 JWT (HS256). 담당자는 토큰의 sub로만 확정한다."""

import logging
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta

import jwt

log = logging.getLogger("ripeye.auth")

AUDIENCE = "ripeye-responder"
ALGORITHM = "HS256"
MAX_FAILURES = 5
LOCK_SECONDS = 60.0


class LoginGuard:
    """담당자별 PIN 연속 실패 제한(5회 실패 시 60초 잠금). 명단의 ID만 추적해 크기가 고정이다."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float]] = {}

    def locked_for(self, responder_id: str) -> float:
        with self._lock:
            fails, until = self._state.get(responder_id, (0, 0.0))
            now = self._clock()
            if fails >= MAX_FAILURES and now < until:
                return until - now
            if fails >= MAX_FAILURES:
                self._state.pop(responder_id, None)
            return 0.0

    def failed(self, responder_id: str) -> None:
        with self._lock:
            fails, _ = self._state.get(responder_id, (0, 0.0))
            self._state[responder_id] = (fails + 1, self._clock() + LOCK_SECONDS)

    def succeeded(self, responder_id: str) -> None:
        with self._lock:
            self._state.pop(responder_id, None)


def check_pin(expected: str | None, supplied: str) -> bool:
    """상수 시간 비교. 기대 PIN이 없으면(설정 안 됨) 항상 거부하되 비교 시간은 같게 둔다."""
    base = expected if expected else secrets.token_hex(8)
    same = secrets.compare_digest(supplied.encode(), base.encode())
    return bool(expected) and same


def issue_token(
    secret: str, ttl_seconds: int, responder, now: datetime | None = None
) -> tuple[str, datetime]:
    issued = now or datetime.now(UTC)
    expires = issued + timedelta(seconds=ttl_seconds)
    claims = {
        "sub": responder.id,
        "role": responder.role,
        "zoneId": responder.zoneId,
        "aud": AUDIENCE,
        "iat": int(issued.timestamp()),
        "exp": int(expires.timestamp()),
    }
    return jwt.encode(claims, secret, algorithm=ALGORITHM), expires


def looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2


def verify_token(secret: str, token: str) -> str | None:
    """유효하면 sub(담당자 ID), 아니면 None. alg:none·다른 알고리즘·aud 불일치·만료는 모두 거부."""
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            options={"require": ["sub", "exp", "iat", "aud"]},
        )
    except jwt.PyJWTError:
        return None
    sub = claims.get("sub")
    return sub if isinstance(sub, str) and sub else None
