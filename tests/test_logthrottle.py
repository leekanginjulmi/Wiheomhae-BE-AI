import logging

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.ripeye.logthrottle import WindowThrottle

LOG = logging.getLogger("ripeye.test")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def lines(caplog, text):
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


def test_first_five_then_suppressed_summary_on_next_window(caplog):
    clock = Clock()
    th = WindowThrottle(limit=5, window_s=60, clock=clock)
    with caplog.at_level(logging.WARNING, logger="ripeye.test"):
        for _ in range(1000):
            th.warning(LOG, "401", "401 failed")
        assert len(lines(caplog, "401 failed")) == 5
        assert lines(caplog, "suppressed") == []  # 창이 끝나기 전에는 요약이 없다
        clock.t = 61
        th.warning(LOG, "401", "401 failed")
    assert lines(caplog, "suppressed") == ["401: suppressed 995"]
    assert len(lines(caplog, "401 failed")) == 6  # 새 창의 첫 건
    for _ in range(4):
        with caplog.at_level(logging.WARNING, logger="ripeye.test"):
            th.warning(LOG, "401", "401 failed")
    assert len(lines(caplog, "401 failed")) == 10  # 새 창의 처음 5건


def test_keys_are_independent(caplog):
    th = WindowThrottle(limit=2, window_s=60, clock=Clock())
    with caplog.at_level(logging.WARNING, logger="ripeye.test"):
        for _ in range(5):
            th.warning(LOG, "a", "A")
            th.warning(LOG, "b", "B")
    assert len(lines(caplog, "A")) == 2 and len(lines(caplog, "B")) == 2


def test_flush_reports_pending_and_reset_clears(caplog):
    th = WindowThrottle(limit=1, window_s=60, clock=Clock())
    with caplog.at_level(logging.WARNING, logger="ripeye.test"):
        for _ in range(4):
            th.warning(LOG, "k", "msg")
        th.flush(LOG)
        th.flush(LOG)  # 두 번째는 남은 게 없다
    assert lines(caplog, "suppressed") == ["k: suppressed 3"]
    th.reset()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RIPEYE_ADMIN_TOKEN", "t")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def test_1000_unauthenticated_requests_log_at_most_five_lines(client, caplog):
    with caplog.at_level(logging.WARNING, logger="ripeye.api"):
        codes = {client.get("/demo/api/admin/scene").status_code for _ in range(1000)}
    assert codes == {401}  # 응답은 그대로
    assert len(lines(caplog, "401 admin auth failed")) == 5


def test_409_conflicts_are_never_throttled(client, caplog):
    auth = {"Authorization": "Bearer t"}
    body = {"action": "PUBLISH", "expectedVersion": 9}
    with caplog.at_level(logging.WARNING, logger="ripeye.api"):
        for _ in range(1000):
            assert (
                client.post("/demo/api/admin/zones/A/closure", json=body, headers=auth).status_code
                == 409
            )
    assert len(lines(caplog, "409 zone=A")) == 1000
