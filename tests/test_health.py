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


def test_health_db_returns_503_when_database_is_down():
    """실제로 연결이 거부되는 주소(127.0.0.1:1)로 SQLAlchemy 오류 경로를 확인한다."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(
        "postgresql+psycopg://u:p@127.0.0.1:1/x", connect_args={"connect_timeout": 2}
    )

    def broken():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = broken
    try:
        res = client.get("/health/db")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
    assert res.status_code == 503
    assert res.json() == {"error": "SERVICE_UNAVAILABLE", "detail": "database unavailable"}


def test_demo_api_does_not_touch_the_database():
    """DB 세션을 만들 수 없게 해도 /demo/health와 /health는 영향이 없다."""

    def boom():
        raise AssertionError("DB must not be used")
        yield

    app.dependency_overrides[get_db] = boom
    try:
        with TestClient(app) as c:  # lifespan 실행
            assert c.get("/demo/health").status_code == 200
            assert c.get("/health").status_code == 200
            assert c.get("/demo/api/public/zones/A").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_app_title_uses_project_name():
    assert app.title == "Wiheomhae-BE-AI"
    assert client.get("/openapi.json").json()["info"]["title"] == "Wiheomhae-BE-AI"


def test_openapi_has_unique_operation_ids_and_no_warnings():
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        app.openapi_schema = None  # 캐시를 비워 문서를 다시 만든다
        spec = app.openapi()
    ids = [op["operationId"] for item in spec["paths"].values() for op in item.values()]
    assert len(ids) == len(set(ids))
    assert "head" not in spec["paths"]["/demo/health"]
