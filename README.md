# JULMI-BE-AI

FastAPI + uv + Docker

## 로컬 실행
```bash
uv sync
uv run fastapi dev app/main.py
```

## Docker
```bash
docker compose up --build
# 개발(리로드): docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

http://localhost:8000/docs · `/health`

## 테스트 / 린트
```bash
uv run pytest
uv run ruff check . && uv run ruff format .
```
