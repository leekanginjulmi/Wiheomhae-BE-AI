"""AI 서버 흉내(개발·시연 리허설용). 번들의 sceneId 결과를 그대로 돌려준다.

uv run uvicorn app.ripeye.mock_ai:app --port 9000
실제 AI 서버가 같은 계약(app/ripeye/ai_client.py)을 지키면 이 서버를 대체한다.
"""

import json
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse

BUNDLE = Path(
    os.environ.get(
        "MOCK_AI_BUNDLE", Path(__file__).resolve().parents[2] / "fixtures" / "bundle.v1.json"
    )
)

app = FastAPI(title="Mock AI server")
_scenes = {s["sceneId"]: s for s in json.loads(BUNDLE.read_text(encoding="utf-8"))["scenes"]}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/analyze")
async def analyze(
    file: Annotated[UploadFile, File()],
    sceneId: Annotated[str, Form()],
    cameraId: Annotated[str, Form()],
):
    await file.read()
    scene = _scenes.get(sceneId)
    if scene is None:
        return JSONResponse({"error": "UNKNOWN_SCENE"}, status_code=404)
    return {"rip": scene["rip"], "people": scene["people"]}
