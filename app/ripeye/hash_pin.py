"""담당자 PIN 해시 생성: uv run python -m app.ripeye.hash_pin  (PIN은 입력 시 화면에 보이지 않는다)

출력값을 명단 파일의 pinHash 또는 RIPEYE_DEFAULT_PIN_HASH에 넣는다.
"""

import getpass
import sys

from app.ripeye.auth import hash_pin


def main(argv: list[str] | None = None) -> int:
    pin = getpass.getpass("PIN: ")
    if len(pin) < 4:
        print("PIN은 4자 이상이어야 합니다", file=sys.stderr)
        return 1
    if getpass.getpass("PIN 확인: ") != pin:
        print("두 입력이 다릅니다", file=sys.stderr)
        return 1
    print(hash_pin(pin))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
