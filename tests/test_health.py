from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app

client = TestClient(app)


class FakeSession:
    def execute(self, *_args, **_kwargs):
        return 1


def test_health():
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_health_db():
    app.dependency_overrides[get_db] = lambda: FakeSession()
    try:
        res = client.get("/health/db")
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
