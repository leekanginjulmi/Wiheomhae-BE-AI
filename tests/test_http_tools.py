import socket
import threading
import time

import pytest
import uvicorn

from app.config import get_settings
from app.main import app
from app.ripeye.load_poll import main as load_main
from app.ripeye.load_poll import percentile, report, run
from app.ripeye.verify_http import main as verify_main

TOKEN = "tool-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(monkeypatch):
    """프로세스 안에서 실제 uvicorn 서버를 띄운다(매번 초기 상태)."""
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", TOKEN)
    monkeypatch.delenv("RIPEYE_BUNDLE_PATH", raising=False)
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


def test_verify_http_passes_on_fresh_server(server, tmp_path, capsys):
    out = tmp_path / "record.md"
    assert verify_main(["--base-url", server, "--token", TOKEN, "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "10/10 PASS" in text and "FAIL" not in text
    saved = out.read_text(encoding="utf-8")
    assert "이전 버전으로 해제" in saved and "| 409" in saved


def test_verify_http_fails_with_wrong_token_and_skips_rest(server, capsys):
    assert verify_main(["--base-url", server, "--token", "wrong"]) == 1
    text = capsys.readouterr().out
    assert "FAIL" in text and "SKIP" in text
    assert "1/10 PASS" in text  # health만 통과


def test_verify_http_fails_on_used_server(server, capsys):
    assert verify_main(["--base-url", server, "--token", TOKEN]) == 0
    capsys.readouterr()
    assert verify_main(["--base-url", server, "--token", TOKEN]) == 1  # 이미 상태가 바뀜
    assert "서버를 재시작해 초기 상태에서 실행" in capsys.readouterr().out


def test_verify_http_connection_refused_is_a_clean_failure(capsys):
    port = free_port()
    assert verify_main(["--base-url", f"http://127.0.0.1:{port}", "--token", TOKEN]) == 1
    assert "요청 실패" in capsys.readouterr().out


def test_load_poll_measures_reflection_time(server):
    r = run(server, TOKEN, clients=6, seconds=4)
    assert r["publish_status"] == 200
    assert r["errors"] == 0
    assert r["requests"] >= 6 * 3  # 1초 간격으로 약 4번씩
    assert r["clients_seen"] == 6
    assert 0 <= r["reflect_max_s"] <= 2.0  # 폴링 간격 1초 + 여유
    assert r["p95_ms"] < 500
    text = report(r)
    assert "반영 시간: 6/6대 확인" in text and "errors=0" in text


def test_load_poll_cli_exit_codes(server, capsys):
    assert (
        load_main(["--base-url", server, "--token", TOKEN, "--clients", "3", "--seconds", "3"]) == 0
    )
    assert capsys.readouterr().out.strip().endswith("PASS")
    # 같은 서버를 다시 쓰면 이미 게시된 상태라 게시가 409 → FAIL
    assert (
        load_main(["--base-url", server, "--token", TOKEN, "--clients", "2", "--seconds", "2"]) == 1
    )


def test_load_poll_unreachable_server(capsys):
    port = free_port()
    assert (
        load_main(
            [
                "--base-url",
                f"http://127.0.0.1:{port}",
                "--token",
                TOKEN,
                "--clients",
                "1",
                "--seconds",
                "1",
            ]
        )
        == 1
    )
    assert "FAIL" in capsys.readouterr().out


def test_percentile():
    assert percentile([], 95) == 0.0
    assert percentile([10.0], 95) == 10.0
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile(list(range(1, 101)), 95) == 95
