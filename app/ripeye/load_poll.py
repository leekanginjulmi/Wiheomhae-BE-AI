"""폰 여러 대의 폴링 부하와 게시 반영 시간 측정 (명세 §3.2 폴링 규칙, §7).

uv run python -m app.ripeye.load_poll --base-url http://127.0.0.1:8001 --token $RIPEYE_ADMIN_TOKEN \
    --clients 20 --seconds 10

클라이언트마다 앞 요청이 끝난 1초 뒤 같은 URL을 다시 조회하고, 요청당 2초에 중단한다.
도중에 A 구역 게시를 1회 호출해, 게시 응답 이후 모든 클라이언트가 새 버전을 볼 때까지의 시간을 잰다.
초기 상태(구역 A: UNCONFIRMED)의 서버에서 실행한다.
"""

import argparse
import random
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field

import httpx

POLL_GAP_S = 1.0
REQUEST_TIMEOUT_S = 2.0


@dataclass
class ClientLog:
    latencies_ms: list[float] = field(default_factory=list)
    errors: int = 0
    seen_at: float | None = None  # 새 버전을 처음 본 시각 (perf_counter)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))]


def run(
    base_url: str,
    token: str,
    clients: int,
    seconds: float,
    zone: str | None = None,
    target_kind: str = "zone",
) -> dict:
    """target_kind: zone = 공개 구역 조회(기본), snapshot = 관리자 15구역 스냅샷."""
    auth = {"Authorization": f"Bearer {token}"}
    if target_kind == "snapshot":
        zone = zone or "5"
        url, poll_headers = "/demo/api/admin/zones", auth

        def version_of(body: dict) -> int:
            return next(z for z in body["zones"] if z["zoneId"] == zone)["closure"]["version"]

    else:
        zone = zone or "A"
        url, poll_headers = f"/demo/api/public/zones/{zone}", {}

        def version_of(body: dict) -> int:
            return body["closure"]["version"]

    with httpx.Client(base_url=base_url, timeout=5) as admin:
        start_version = version_of(admin.get(url, headers=poll_headers).json())
    target = start_version + 1
    stop = threading.Event()
    logs = [ClientLog() for _ in range(clients)]
    published_at: list[float] = []

    def poller(log: ClientLog) -> None:
        # 실제 폰은 접속 시점이 제각각이다. 동기화되면 반영 시간이 낙관적으로 나오므로 흩뜨린다.
        stop.wait(random.random() * POLL_GAP_S)
        with httpx.Client(base_url=base_url, timeout=REQUEST_TIMEOUT_S) as c:
            while not stop.is_set():
                t = time.perf_counter()
                try:
                    res = c.get(url, headers=poll_headers)
                    log.latencies_ms.append((time.perf_counter() - t) * 1000)
                    if res.status_code != 200:
                        log.errors += 1
                    elif log.seen_at is None and version_of(res.json()) >= target:
                        log.seen_at = time.perf_counter()
                except httpx.HTTPError:
                    log.errors += 1
                stop.wait(POLL_GAP_S)

    threads = [threading.Thread(target=poller, args=(log,), daemon=True) for log in logs]
    for th in threads:
        th.start()

    stop.wait(seconds / 2)
    publish_status = 0
    with httpx.Client(base_url=base_url, timeout=5) as admin:
        try:
            res = admin.post(
                f"/demo/api/admin/zones/{zone}/closure",
                json={"action": "PUBLISH", "expectedVersion": start_version},
                headers={"Authorization": f"Bearer {token}"},
            )
            publish_status = res.status_code
        except httpx.HTTPError:
            publish_status = 0
    published_at.append(time.perf_counter())
    stop.wait(seconds / 2)
    stop.set()
    for th in threads:
        th.join(timeout=REQUEST_TIMEOUT_S + 2)

    latencies = [x for log in logs for x in log.latencies_ms]
    reflect = [log.seen_at - published_at[0] for log in logs if log.seen_at is not None]
    return {
        "clients": clients,
        "seconds": seconds,
        "requests": len(latencies),
        "errors": sum(log.errors for log in logs),
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "max_ms": max(latencies, default=0.0),
        "publish_status": publish_status,
        "clients_seen": len(reflect),
        "reflect_min_s": min(reflect, default=float("nan")),
        "reflect_p50_s": statistics.median(reflect) if reflect else float("nan"),
        "reflect_max_s": max(reflect, default=float("nan")),
    }


def report(r: dict) -> str:
    return "\n".join(
        [
            f"clients={r['clients']} seconds={r['seconds']} publish={r['publish_status']}",
            f"requests={r['requests']} errors={r['errors']}",
            f"latency p50={r['p50_ms']:.1f}ms p95={r['p95_ms']:.1f}ms max={r['max_ms']:.1f}ms",
            f"반영 시간: {r['clients_seen']}/{r['clients']}대 확인, "
            f"min={r['reflect_min_s']:.2f}s p50={r['reflect_p50_s']:.2f}s "
            f"max={r['reflect_max_s']:.2f}s",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ripeye.load_poll")
    ap.add_argument("--base-url", default="http://127.0.0.1:8001")
    ap.add_argument("--token", required=True)
    ap.add_argument("--clients", type=int, default=20)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--target", choices=["zone", "snapshot"], default="zone")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        r = run(args.base_url, args.token, args.clients, args.seconds, target_kind=args.target)
    except (httpx.HTTPError, KeyError, StopIteration) as e:
        print(f"FAIL: 서버에 접속하지 못했거나 초기 상태가 아닙니다 ({type(e).__name__})")
        return 1
    print(report(r))
    ok = r["errors"] == 0 and r["publish_status"] == 200 and r["clients_seen"] == r["clients"]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
