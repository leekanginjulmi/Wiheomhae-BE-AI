"""웹 빌드 정적 서빙 (명세 §8): /demo/travel.html, admin.html, board.html, lab.html."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app.ripeye.errors import ApiError

router = APIRouter(prefix="/demo")


def _not_found() -> ApiError:
    return ApiError(404, "NOT_FOUND", "no such page")


@router.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
def serve(path: str, request: Request) -> Any:
    root: Path | None = request.app.state.web_dir
    if root is None or not path:
        raise _not_found()
    try:
        target = (root / path).resolve()
    except (OSError, ValueError):  # NUL 문자 등
        raise _not_found() from None
    # 폴더 밖(../, 심볼릭 링크 우회)과 디렉터리는 허용하지 않는다.
    if root not in target.parents or not target.is_file():
        raise _not_found()
    return FileResponse(target, headers={"Cache-Control": "no-cache"})
