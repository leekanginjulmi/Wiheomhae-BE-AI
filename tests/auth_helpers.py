"""담당자 JWT 테스트 도우미. 로그인을 거치지 않고 같은 비밀키로 토큰을 직접 만든다."""

from datetime import UTC, datetime, timedelta

import jwt

from app.ripeye import auth

SECRET = "t" * 40
PIN = "123456"
# 테스트에서는 반복 횟수를 낮춰 빠르게 계산한다(형식과 검증 경로는 운영과 같다).
PIN_HASH = auth.hash_pin(PIN, iterations=1000, salt_hex="ab" * 16)


def token_for(responder_id: str, secret: str = SECRET, ttl: int = 3600) -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": responder_id,
        "aud": auth.AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


def rh(responder_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token_for(responder_id)}"}
