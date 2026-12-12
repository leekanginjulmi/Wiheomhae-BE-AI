"""명세 §6 호출 시퀀스를 실제 서버에 보내 PASS/FAIL과 응답 시간을 기록한다.

uv run python -m app.ripeye.verify_http --base-url http://127.0.0.1:8001 --token $RIPEYE_ADMIN_TOKEN

초기 상태(구역 A·B 모두 UNCONFIRMED, version 0)의 서버에서 실행해야 한다. 첫 실패에서 멈춘다.

--flow admin: 15구역 스냅샷, 확인 요청, 담당자 인박스, 에스컬레이션까지 확인한다.
uv run python -m app.ripeye.verify_http --flow admin --token $RIPEYE_ADMIN_TOKEN \
    --responder-pin <담당자 PIN> [--escalation-seconds 20]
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

    # 관리자 흐름 -------------------------------------------------------
    def run_admin(self, responder_pin: str, escalation_seconds: float = 20.0) -> bool:
        base = "/demo/api/admin"
        resp = "/demo/api/responder"
        zone = "5"
        hold: dict[str, str] = {}

        tokens: dict[str, str] = {}

        def rh(rid: str) -> dict[str, str]:
            """담당자 로그인으로 JWT를 받아 쓴다(담당자별 1회). 실패하면 빈 토큰으로 호출해 FAIL."""
            if rid not in tokens:
                try:
                    res = self.http.post(
                        f"{resp}/login", json={"responderId": rid, "pin": responder_pin}
                    )
                    tokens[rid] = (
                        res.json().get("accessToken", "") if res.status_code == 200 else ""
                    )
                except (httpx.HTTPError, ValueError):
                    tokens[rid] = ""
            return {"Authorization": f"Bearer {tokens[rid]}"}

        def post(path: str, body: dict | None = None, headers: dict | None = None):
            return lambda: self.http.post(path, json=body, headers=headers or self.auth)

        def get(path: str, headers: dict | None = None):
            return lambda: self.http.get(path, headers=headers or self.auth)

        def snapshot_ok(r: httpx.Response) -> str | None:
            if r.status_code != 200:
                return "기대 200"
            ids = [z["zoneId"] for z in r.json()["zones"]]
            return None if ids == [str(i) for i in range(1, 16)] else f"구역 목록 불일치: {ids}"

        def created(r: httpx.Response) -> str | None:
            if r.status_code != 201:
                return "기대 201 (초기 상태 서버인지 확인)"
            body = r.json()
            hold["rid"] = body["requestId"]
            return None if (body["status"], body["version"]) == ("open", 0) else "open v0이 아님"

        def dispatched(r: httpx.Response) -> str | None:
            if r.status_code != 200:
                return "기대 200"
            b = r.json()
            return None if (b["status"], b["stage"]) == ("dispatched", 1) else f"{b['status']}"

        def inbox_has(state: str) -> Callable[[httpx.Response], str | None]:
            def check(r: httpx.Response) -> str | None:
                if r.status_code != 200:
                    return "기대 200"
                items = [i for i in r.json()["requests"] if i["requestId"] == hold["rid"]]
                if not items:
                    return "인박스에 요청 없음"
                return None if items[0]["recipientState"] == state else items[0]["recipientState"]

            return check

        def zone_request(status: str | None) -> Callable[[httpx.Response], str | None]:
            def check(r: httpx.Response) -> str | None:
                if r.status_code != 200:
                    return "기대 200"
                z = next(x for x in r.json()["zones"] if x["zoneId"] == zone)
                got = z["request"]["status"] if z["request"] else None
                return None if got == status else f"스냅샷 요청 상태 {got}"

            return check

        def wait_stage2() -> httpx.Response:
            deadline = time.perf_counter() + escalation_seconds * 2 + 3
            started = time.perf_counter()
            while True:
                res = self.http.get(f"{base}/requests/{hold['rid']}", headers=self.auth)
                if res.status_code != 200 or res.json()["stage"] >= 2:
                    hold["stage2_at"] = f"{time.perf_counter() - started:.2f}s"
                    return res
                if time.perf_counter() > deadline:
                    return res
                time.sleep(0.05)

        def stage2(r: httpx.Response) -> str | None:
            return None if r.status_code == 200 and r.json()["stage"] == 2 else "stage 2 미도달"

        def acked_stage2(r: httpx.Response) -> str | None:
            if r.status_code != 200:
                return "기대 200"
            b = r.json()
            return None if (b["ackedBy"], b["ackedStage"]) == ("Z04-L", 2) else f"{b['ackedBy']}"

        def released(r: httpx.Response) -> str | None:
            ok = r.status_code == 200 and r.json()["status"] == "released"
            return None if ok else "해제 실패"

        def closure_state(status: str, version: int) -> Callable[[httpx.Response], str | None]:
            return lambda r: self._closure(r, status, version)

        zone_closure = f"{resp}/zones/{zone}/closure"
        self.step("health", "200", get("/demo/health"), self.status(200))
        self.step("스냅샷 15구역", "200 · 1~15 순서", get(f"{base}/zones"), snapshot_ok)
        self.step(
            "요청 생성(구역 5)",
            "201 · open v0",
            post(f"{base}/requests", {"zoneId": zone, "kind": "person_in_rip"}),
            created,
        )
        self.step(
            "호출",
            "200 · dispatched stage 1",
            lambda: self.http.post(
                f"{base}/requests/{hold['rid']}/dispatch",
                json={"expectedVersion": 0},
                headers=self.auth,
            ),
            dispatched,
        )
        self.step(
            "스냅샷에 요청 반영",
            "구역 5 dispatched",
            get(f"{base}/zones"),
            zone_request("dispatched"),
        )
        self.step(
            "구역 담당 인박스(Z05-M1)",
            "received",
            get(f"{resp}/inbox", rh("Z05-M1")),
            inbox_has("received"),
        )
        self.step(
            "다른 구역 담당자 확인(Z09-L)",
            "403",
            lambda: self.http.post(f"{resp}/requests/{hold['rid']}/ack", headers=rh("Z09-L")),
            self.status(403),
        )
        r = self.step(
            f"stage 2 도달(최대 {escalation_seconds * 2 + 3:.0f}초)", "stage 2", wait_stage2, stage2
        )
        if r is not None and self.steps[-1].ok:
            self.steps[-1].actual += f" @{hold['stage2_at']}"
        self.step(
            "인접 조장 인박스(Z04-L)",
            "received",
            get(f"{resp}/inbox", rh("Z04-L")),
            inbox_has("received"),
        )
        self.step(
            "인접 조장 확인",
            "200 · ackedStage 2",
            lambda: self.http.post(f"{resp}/requests/{hold['rid']}/ack", headers=rh("Z04-L")),
            acked_stage2,
        )
        self.step(
            "확인자 아닌 담당자 해제(Z05-M1)",
            "403",
            lambda: self.http.post(f"{resp}/requests/{hold['rid']}/release", headers=rh("Z05-M1")),
            self.status(403),
        )
        self.step(
            "확인자 해제(Z04-L)",
            "200 · released",
            lambda: self.http.post(f"{resp}/requests/{hold['rid']}/release", headers=rh("Z04-L")),
            lambda r: (
                None if r.status_code == 200 and r.json()["status"] == "released" else "해제 실패"
            ),
        )
        self.step(
            "담당자 통제 게시",
            "CLOSED v1",
            post(zone_closure, {"action": "PUBLISH", "expectedVersion": 0}, rh("Z05-L")),
            closure_state("CLOSED", 1),
        )
        self.step(
            "담당자 통제 해제",
            "LIFTED v2",
            post(zone_closure, {"action": "LIFT", "expectedVersion": 1}, rh("Z05-L")),
            closure_state("LIFTED", 2),
        )
        self.step(
            "스냅샷: 요청 해제됨",
            "구역 5 요청 없음",
            get(f"{base}/zones"),
            zone_request(None),
        )
        return not self.failed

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
    ap.add_argument("--flow", choices=["zones", "admin"], default="zones")
    ap.add_argument("--responder-pin", help="--flow admin에서 담당자 로그인에 쓰는 PIN")
    ap.add_argument("--escalation-seconds", type=float, default=20.0)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if args.flow == "admin" and not args.responder_pin:
        ap.error("--flow admin requires --responder-pin")
    v = Verifier(args.base_url, args.token)
    if args.flow == "admin":
        ok = v.run_admin(args.responder_pin, args.escalation_seconds)
    else:
        ok = v.run()
    table = v.table()
    print(table)
    if args.out:
        args.out.write_text(table + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
