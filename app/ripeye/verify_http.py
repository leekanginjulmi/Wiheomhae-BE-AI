"""명세 §6 호출 시퀀스를 실제 서버에 보내 PASS/FAIL과 응답 시간을 기록한다.

uv run python -m app.ripeye.verify_http --base-url http://127.0.0.1:8001 --token $RIPEYE_ADMIN_TOKEN

초기 상태(구역 A·B 모두 UNCONFIRMED, version 0)의 서버에서 실행해야 한다. 첫 실패에서 멈춘다.
"""

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx


@dataclass
class Step:
    name: str
    expected: str
    actual: str = ""
    ok: bool = False
    ms: float | None = None


class Verifier:
    def __init__(self, base_url: str, token: str, timeout: float = 5.0) -> None:
        self.http = httpx.Client(base_url=base_url, timeout=timeout)
        self.auth = {"Authorization": f"Bearer {token}"}
        self.steps: list[Step] = []
        self.failed = False

    def step(
        self,
        name: str,
        expected: str,
        call: Callable[[], httpx.Response],
        check: Callable[[httpx.Response], str | None],
    ) -> httpx.Response | None:
        """check가 None이면 PASS, 문자열이면 그 내용으로 FAIL."""
        s = Step(name, expected)
        self.steps.append(s)
        if self.failed:
            s.actual = "SKIP (앞 단계 실패)"
            return None
        t = time.perf_counter()
        try:
            res = call()
        except httpx.HTTPError as e:
            s.actual = f"요청 실패: {type(e).__name__}"
            self.failed = True
            return None
        s.ms = (time.perf_counter() - t) * 1000
        problem = check(res)
        s.ok = problem is None
        s.actual = f"{res.status_code}" + ("" if s.ok else f" — {problem}")
        self.failed = not s.ok
        return res

    # 검사 함수 -----------------------------------------------------------
    @staticmethod
    def status(code: int) -> Callable[[httpx.Response], str | None]:
        return lambda r: None if r.status_code == code else f"기대 {code}"

    def closure(self, zone: str, action: str, version: int) -> Callable[[], httpx.Response]:
        return lambda: self.http.post(
            f"/demo/api/admin/zones/{zone}/closure",
            json={"action": action, "expectedVersion": version},
            headers=self.auth,
        )

    def scene_call(self, sid: str) -> Callable[[], httpx.Response]:
        return lambda: self.http.post(
            "/demo/api/admin/scene", json={"sceneId": sid}, headers=self.auth
        )

    def public(self, zone: str) -> Callable[[], httpx.Response]:
        return lambda: self.http.get(f"/demo/api/public/zones/{zone}")

    def expect(self, status: str, version: int) -> Callable[[httpx.Response], str | None]:
        return lambda r: self._closure(r, status, version)

    def run(self) -> bool:
        self.step("health", "200", lambda: self.http.get("/demo/health"), self.status(200))
        self.step("장면 S02 선택", "200", self.scene_call("S02"), lambda r: self._scene(r, "S02"))
        r = self.step("A 초기 상태", "UNCONFIRMED v0", self.public("A"), self._initial)
        v0 = r.json()["closure"]["version"] if r is not None and r.status_code == 200 else 0
        closed, lifted = v0 + 1, v0 + 2
        self.step(
            "A 게시",
            f"CLOSED v{closed}",
            self.closure("A", "PUBLISH", v0),
            self.expect("CLOSED", closed),
        )
        self.step("B 영향 없음", "UNCONFIRMED v0", self.public("B"), self.expect("UNCONFIRMED", 0))
        self.step(
            "이전 버전으로 해제",
            "409 + 현재 버전",
            self.closure("A", "LIFT", v0),
            lambda r: self._conflict(r, closed, "CLOSED"),
        )
        no_token = {"action": "LIFT", "expectedVersion": closed}
        self.step(
            "토큰 없이 해제",
            "401",
            lambda: self.http.post("/demo/api/admin/zones/A/closure", json=no_token),
            self.status(401),
        )
        self.step("장면 S04 선택", "200", self.scene_call("S04"), lambda r: self._scene(r, "S04"))
        self.step(
            "S04 후에도 통제 유지",
            f"CLOSED v{closed}",
            self.public("A"),
            self.expect("CLOSED", closed),
        )
        self.step(
            "A 해제",
            f"LIFTED v{lifted}",
            self.closure("A", "LIFT", closed),
            self.expect("LIFTED", lifted),
        )
        return not self.failed

    def _initial(self, r: httpx.Response) -> str | None:
        problem = self._closure(r, "UNCONFIRMED", 0)
        return None if problem is None else f"{problem} — 서버를 재시작해 초기 상태에서 실행"

    @staticmethod
    def _scene(r: httpx.Response, sid: str) -> str | None:
        if r.status_code != 200:
            return "기대 200 (인증·번들 확인)"
        return None if r.json()["scene"]["sceneId"] == sid else "다른 장면"

    @staticmethod
    def _closure(r: httpx.Response, status: str, version: int) -> str | None:
        if r.status_code != 200:
            return "기대 200 (초기 상태 서버인지 확인)"
        c = r.json()["closure"]
        if (c["status"], c["version"]) != (status, version):
            return f"기대 {status} v{version}, 실제 {c['status']} v{c['version']}"
        if status != "UNCONFIRMED" and not c["confirmedAt"]:
            return "confirmedAt 없음"
        return None

    @staticmethod
    def _conflict(r: httpx.Response, version: int, status: str) -> str | None:
        if r.status_code != 409:
            return "기대 409"
        b = r.json()
        if (b.get("currentVersion"), b.get("currentStatus")) != (version, status):
            return f"currentVersion/currentStatus 불일치: {b}"
        return None

    def table(self) -> str:
        lines = [
            "| # | 단계 | 기대 | 실제 | 결과 | 시간(ms) |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for i, s in enumerate(self.steps, 1):
            result = "PASS" if s.ok else ("SKIP" if s.actual.startswith("SKIP") else "FAIL")
            ms = f"{s.ms:.1f}" if s.ms is not None else "-"
            lines.append(f"| {i} | {s.name} | {s.expected} | {s.actual} | {result} | {ms} |")
        passed = sum(s.ok for s in self.steps)
        lines.append(f"\n{passed}/{len(self.steps)} PASS")
        return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ripeye.verify_http")
    ap.add_argument("--base-url", default="http://127.0.0.1:8001")
    ap.add_argument("--token", required=True)
    ap.add_argument("--out", type=Path, help="결과 표를 마크다운 파일로 저장")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    v = Verifier(args.base_url, args.token)
    ok = v.run()
    table = v.table()
    print(table)
    if args.out:
        args.out.write_text(table + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
