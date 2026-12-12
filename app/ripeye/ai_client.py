"""AI 서버 호출 클라이언트.

계약(제안, AI 팀과 확정 필요):
  GET  {base}/health
  POST {base}/analyze  multipart: file(이미지), sceneId, cameraId
    -> 200 {"rip": {"source", "detections": [{bbox, score}]},
            "people": {"source", "detections": [{bbox, score, inWater, dwellSeconds?}]}}
응답은 번들과 같은 모델(RipGroup, PeopleGroup)로 검증한다. 실패·지연·형식 오류는 모두
AiUnavailable로 돌려 서버가 기존 데이터를 유지하게 한다.
"""

import logging
import mimetypes
import time
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from app.ripeye.bundle import PeopleGroup, RipGroup

log = logging.getLogger("ripeye.ai")


class AiUnavailable(Exception):
    """AI 서버에서 쓸 수 있는 결과를 받지 못함(연결 실패, 시간 초과, 상태 코드, 형식 오류)."""


@dataclass
class AiClient:
    base_url: str
    api_key: str | None = None
    timeout: float = 3.0
    transport: httpx.BaseTransport | None = None  # 테스트용

    def _http(self) -> httpx.Client:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return httpx.Client(
            base_url=self.base_url.rstrip("/"),
            timeout=self.timeout,
            headers=headers,
            transport=self.transport,
        )

    def health(self) -> float:
        """응답 시간(ms). 실패하면 AiUnavailable."""
        started = time.perf_counter()
        try:
            with self._http() as c:
                res = c.get("/health")
        except httpx.HTTPError as e:
            raise AiUnavailable(f"health failed: {type(e).__name__}") from e
        if res.status_code != 200:
            raise AiUnavailable(f"health status {res.status_code}")
        return (time.perf_counter() - started) * 1000

    def analyze(
        self, image: bytes, filename: str, scene_id: str, camera_id: str
    ) -> tuple[RipGroup, PeopleGroup]:
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        try:
            with self._http() as c:
                res = c.post(
                    "/analyze",
                    files={"file": (filename, image, mime)},
                    data={"sceneId": scene_id, "cameraId": camera_id},
                )
        except httpx.HTTPError as e:
            raise AiUnavailable(f"request failed: {type(e).__name__}") from e
        if res.status_code != 200:
            raise AiUnavailable(f"status {res.status_code}")
        try:
            body = res.json()
            return RipGroup.model_validate(body["rip"]), PeopleGroup.model_validate(body["people"])
        except (ValueError, KeyError, TypeError, ValidationError) as e:
            raise AiUnavailable("invalid response body") from e
