"""담당자 로그인과 JWT (HS256). 담당자는 토큰의 sub로만 확정한다."""

import hashlib
import logging
import re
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


PIN_HASH_RE = re.compile(r"^pbkdf2_sha256\$(\d{1,7})\$([0-9a-f]{16,128})\$([0-9a-f]{64})$")
DEFAULT_ITERATIONS = 120_000
MAX_ITERATIONS = 1_000_000
# 없는 담당자·미설정 담당자도 같은 비용으로 계산해 응답 시간으로 존재 여부를 알 수 없게 한다.
_DUMMY = ("0" * 32, DEFAULT_ITERATIONS)


def _derive(pin: str, salt_hex: str, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt_hex), iterations)


def hash_pin(pin: str, iterations: int = DEFAULT_ITERATIONS, salt_hex: str | None = None) -> str:
    """\"pbkdf2_sha256$반복$솔트(hex)$해시(hex)\" 형식. 명단 파일의 pinHash에 넣는다."""
    salt = salt_hex or secrets.token_hex(16)
    return f"pbkdf2_sha256${iterations}${salt}${_derive(pin, salt, iterations).hex()}"


def is_valid_pin_hash(value: str) -> bool:
    m = PIN_HASH_RE.match(value)
    return bool(m) and 1 <= int(m.group(1)) <= MAX_ITERATIONS


def verify_pin(stored: str | None, supplied: str) -> bool:
    """PIN 해시 검증(상수 시간 비교). 해시가 없거나 형식이 틀리면 더미 계산 후 거부한다."""
    m = PIN_HASH_RE.match(stored) if stored else None
    if not m or not 1 <= int(m.group(1)) <= MAX_ITERATIONS:
        _derive(supplied, *_DUMMY)
        return False
    digest = _derive(supplied, m.group(2), int(m.group(1)))
    return secrets.compare_digest(digest, bytes.fromhex(m.group(3)))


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
