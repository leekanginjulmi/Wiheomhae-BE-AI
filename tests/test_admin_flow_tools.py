import socket
import threading
import time

import pytest
import uvicorn

from app.config import get_settings
from app.main import app
from app.ripeye.load_poll import main as load_main
from app.ripeye.load_poll import run
from app.ripeye.verify_http import main as verify_main

ADMIN = "adm-tok"
RESP = "resp-tok"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(monkeypatch):
    """에스컬레이션 단계를 2초로 줄인 실제 uvicorn 서버(매번 초기 상태)."""
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", ADMIN)
    monkeypatch.setenv("RIPEYE_RESPONDER_TOKEN", RESP)
    monkeypatch.setenv("RIPEYE_ESCALATION_SECONDS", "2")
    monkeypatch.delenv("RIPEYE_BUNDLE_PATH", raising=False)
    monkeypatch.delenv("RIPEYE_ROSTER_PATH", raising=False)
    get_settings.cache_clear()
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(timeout=5)
    get_settings.cache_clear()


def admin_args(base, **kw):
    args = ["--base-url", base, "--token", kw.get("token", ADMIN), "--flow", "admin",
            "--responder-token", kw.get("resp", RESP), "--escalation-seconds", "2"]  # fmt: skip
    return args


def test_admin_flow_passes_within_10_seconds(server, tmp_path, capsys):
    out = tmp_path / "admin.md"
    start = time.perf_counter()
    code = verify_main([*admin_args(server), "--out", str(out)])
    took = time.perf_counter() - start
    text = capsys.readouterr().out
    assert code == 0 and "FAIL" not in text and "SKIP" not in text
    assert "15/15 PASS" in text
    assert took < 10, took
    saved = out.read_text(encoding="utf-8")
    assert "stage 2 도달" in saved and "@" in saved  # 도달 시각 기록


def test_admin_flow_fails_on_wrong_responder_token_and_skips_rest(server, capsys):
    code = verify_main(admin_args(server, resp="bad"))
    text = capsys.readouterr().out
    assert code == 1 and "FAIL" in text and "SKIP" in text
    assert "5/15 PASS" in text  # 호출·스냅샷 반영까지 통과, 담당자 인박스에서 실패


def test_admin_flow_on_used_server_asks_for_restart(server, capsys):
    assert verify_main(admin_args(server)) == 0
    capsys.readouterr()
    assert verify_main(admin_args(server)) == 1
    assert "초기 상태 서버인지 확인" in capsys.readouterr().out


def test_admin_flow_requires_responder_token(capsys):
    with pytest.raises(SystemExit) as e:
        verify_main(["--flow", "admin", "--token", ADMIN])
    assert e.value.code == 2
    assert "--responder-token" in capsys.readouterr().err


def test_legacy_flow_unchanged(server, capsys):
    assert verify_main(["--base-url", server, "--token", ADMIN]) == 0
    assert "10/10 PASS" in capsys.readouterr().out


def test_snapshot_polling_measures_reflection(server):
    r = run(server, ADMIN, clients=6, seconds=4, target_kind="snapshot")
    assert r["publish_status"] == 200 and r["errors"] == 0
    assert r["clients_seen"] == 6 and r["reflect_max_s"] <= 2.0
    assert r["requests"] >= 6 * 3


def test_snapshot_cli_and_default_target(server, capsys):
    argv = ["--base-url", server, "--token", ADMIN, "--clients", "3", "--seconds", "3"]
    assert load_main([*argv, "--target", "snapshot"]) == 0
    assert capsys.readouterr().out.strip().endswith("PASS")
    # 기본 대상은 기존과 같은 공개 구역 조회(A구역): 이 서버는 A가 아직 초기 상태
    assert load_main(argv) == 0


def test_snapshot_with_wrong_token_fails_cleanly(server, capsys):
    argv = ["--base-url", server, "--token", "nope", "--clients", "2", "--seconds", "2"]
    assert load_main([*argv, "--target", "snapshot"]) == 1
    assert "FAIL" in capsys.readouterr().out
