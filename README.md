# Wiheomhae-BE-AI

FastAPI + uv + Docker

## 로컬 실행
```bash
uv sync
# 파도눈 명세 §1과 같은 형태 (상태가 메모리에 있으므로 워커 1개)
RIPEYE_ADMIN_TOKEN=<토큰> uv run uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1
# 개발(리로드): uv run fastapi dev app/main.py --port 8001
```

명세의 `ripeye.backend.main:app`은 이 레포에서 `app.main:app`에 해당한다.

## Docker
```bash
docker compose up --build                  # api만 (/demo API는 DB 불필요)
docker compose --profile db up --build     # api + PostgreSQL (/health/db 사용 시)
# 옛 이름으로 만든 DB 볼륨은 계정이 달라 접속되지 않는다 → docker compose --profile db down -v 후 다시 실행
# 개발(리로드): docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

http://localhost:8001/docs · `/health` · `/demo/health`

## 테스트 / 린트
CI(`.github/workflows/ci.yml`)와 같은 명령이다. 커버리지 90% 미만이면 pytest가 실패한다.
```bash
uv sync --locked
uv run pytest --cov=app
uv run ruff check . && uv run ruff format .
```

## 파도눈(RipEye) 시연 API
`/demo` 아래 6개 엔드포인트. 상태는 메모리에 있으므로 **워커 1개**로 실행한다(Dockerfile 기본값).

```bash
RIPEYE_ADMIN_TOKEN=<토큰> uv run uvicorn app.main:app --port 8001 --workers 1
```
- 관리자 API는 `Authorization: Bearer <RIPEYE_ADMIN_TOKEN>`. 토큰이 없으면 모두 401.
- `RIPEYE_BUNDLE_PATH`(선택): 사전 추론 번들. 검증 실패 시 `fixtures/bundle.v1.json`(전체 모의)으로 대체.

### 번들 사전 검사
AI 담당이 넘긴 번들은 서버를 띄우기 전에 먼저 검사한다. 위반을 모두 출력하며, 통과 0 / 실패 1을 종료 코드로 돌려준다.
```bash
uv run python -m app.ripeye.check_bundle path/to/bundle.v1.json
```

### 번들 조립
AI 결과(`manifest.v1.json`, `rip-results.v1.json`, `people-results.v1.json`)를 서버가 읽는 번들로 합친다. 서버와 같은 검사를 통과해야 저장된다.
```bash
uv run python -m app.ripeye.build_bundle --manifest manifest.v1.json \
  --rip rip-results.v1.json --people people-results.v1.json --out out/ [--zone-map S01=A,S02=B]
```
- 기본은 `split=DEMO` 프레임만 사용(`--all-splits`로 전체), `sceneId`·`cameraId`가 같은 결과끼리 결합
- 결과가 없는 프레임은 `UNASSESSABLE`로 조립. `assessment`는 명세 §4 규칙으로 계산
