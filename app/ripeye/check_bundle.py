"""리허설 전 번들 검사: uv run python -m app.ripeye.check_bundle <bundle.v1.json>

통과하면 요약을 출력하고 종료 코드 0, 실패하면 위반을 모두 출력하고 1(인자 오류는 2).
"""

import sys
from pathlib import Path

from app.ripeye.bundle import validate_file


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m app.ripeye.check_bundle <bundle.v1.json>", file=sys.stderr)
        return 2
    path = Path(args[0])
    loaded, errors = validate_file(path)
    if loaded is None:
        print(f"FAIL {path}: {len(errors)} violations")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"OK {path}: {len(loaded.scenes)} scenes, {len(loaded.media)} images")
    for sc in loaded.scenes.values():
        print(
            f"  {sc.sceneId} zone={sc.zoneId} assessment={sc.assessment} "
            f"rip={len(sc.rip.detections)} people={len(sc.people.detections)} "
            f"media={sc.mediaPath or '-'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
