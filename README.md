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

### AI 2 입수객 탐지

- [입수객 추론과 백엔드 JSON 내보내기](docs/water-person-inference.md)
- [입수객 모델과 학습 조건](docs/water-person-model.md)
- [해운대 DEV 탐지·오탐·누락 결과](docs/water-person-evaluation.md)
- [AI 2 사전 분석 재생과 관리자 API 시연](docs/water-person-replay.md)

### API 호출 검증과 부하 측정
서버를 띄운 뒤(초기 상태) 명세 §6 시퀀스와 §7 폴링 부하를 확인한다.
```bash
uv run python -m app.ripeye.verify_http --base-url http://127.0.0.1:8001 --token $RIPEYE_ADMIN_TOKEN --out record.md
# 서버를 재시작해 초기 상태로 돌린 뒤
uv run python -m app.ripeye.load_poll --base-url http://127.0.0.1:8001 --token $RIPEYE_ADMIN_TOKEN --clients 20 --seconds 10
```
- `verify_http`: 단계별 PASS/FAIL과 응답 시간(ms). 첫 실패에서 멈추고 종료 코드 1
- `load_poll`: 클라이언트마다 1초 간격·2초 타임아웃으로 조회하고, 도중 게시를 1회 호출해 모든 클라이언트가 새 버전을 보기까지의 시간(반영 시간)을 잰다

### 관리자 모니터링·호출 API (위험해(海) 기획)
기존 6개 엔드포인트는 그대로이며 아래를 추가했다. 구역은 `A`, `B`와 `"1"`~`"15"`.
- 관리자(Bearer `RIPEYE_ADMIN_TOKEN`): `GET /demo/api/admin/zones`(15구역 스냅샷), `GET /admin/zones/{id}`, `POST·GET /admin/requests`, `POST /admin/requests/{id}/dispatch`
- 담당자(Bearer JWT, `POST /responder/login`으로 발급): `GET /responder/inbox`, `POST /responder/requests/{id}/ack`·`/release`, `POST /responder/zones/{id}/closure`
- 호출 후 `RIPEYE_ESCALATION_SECONDS`(기본 20)마다 구역 담당 → 인접 구역 조장 → 통제소로 넘어가며 각 단계를 요청 `events`에 기록한다
- 명단은 `fixtures/roster.v1.json`(`RIPEYE_ROSTER_PATH`로 교체). 근거와 합의 필요 항목은 `docs/be-review-admin-pivot.md`
- 담당자 근무 상태: `GET /demo/api/admin/responders`(전체 목록·구역별 근무 인원, 토큰 값 제외), `POST /admin/responders/{id}/duty`(`{"onDuty": true|false}`). 변경은 이후 호출부터 반영되고 이미 호출된 요청의 수신자는 바뀌지 않는다. 재시작하면 명단 파일 값으로 돌아간다

### 관리자 흐름 검증·부하 (확인 요청·에스컬레이션)
```bash
# 서버를 초기 상태로 띄운 뒤 (에스컬레이션을 짧게 보려면 RIPEYE_ESCALATION_SECONDS=2)
uv run python -m app.ripeye.verify_http --flow admin --token $RIPEYE_ADMIN_TOKEN \
  --responder-pin <담당자 PIN> --escalation-seconds 20 --out admin-record.md
uv run python -m app.ripeye.load_poll --target snapshot --token $RIPEYE_ADMIN_TOKEN --clients 20 --seconds 10
```
- `--flow admin`: 스냅샷 → 요청 생성·호출 → 담당자 인박스 → 단계 2 도달(시각 기록) → 확인·해제 → 담당자 통제 게시·해제, 15단계 PASS/FAIL
- `--target snapshot`: 관리자 스냅샷을 N대가 1초 간격으로 폴링하며 게시 반영 시간을 잰다. 기본 대상은 기존 공개 구역 조회
- Docker Compose: `RIPEYE_ADMIN_TOKEN`, `RIPEYE_JWT_SECRET`, `RIPEYE_DEFAULT_PIN_HASH`, `RIPEYE_ESCALATION_SECONDS`(기본 20)는 `.env` 없이 셸 환경변수만으로도 컨테이너에 전달된다. 파일 경로 설정(`RIPEYE_BUNDLE_PATH`, `RIPEYE_ROSTER_PATH`)은 파일 마운트가 필요해 `.env`와 볼륨으로 지정한다
- 구역별 재생: 번들의 선택 필드 `playbacks`(`zoneId`, `intervalSeconds` 기본 3, `sceneIds`)가 있으면 `GET /demo/api/admin/playback`, `POST /admin/playback`(`{zoneId, action: start|stop, loop}`)로 구역마다 3초 간격으로 장면이 바뀐다. 재생 중인 구역은 스냅샷·상세가 현재 프레임을 쓰고, 프레임이 바뀔 때마다 자동 요청 규칙을 적용한다
- 자동 요청은 박스 안 입수자의 `dwellSeconds`가 3초 이상일 때만 만든다. 값이 없으면(체류 미확인) 만들지 않는다


- 지도 좌표: `RIPEYE_CALIBRATION_PATH`에 구역별 영상 기준점 4곳·지도 기준점 4곳 보정 파일(예시 `fixtures/calibration.example.json`)을 주면 `GET /demo/api/admin/zones/{id}`에 `mapView`(사람 발 위치, 이안류 네 모서리)가 붙고 `GET /admin/calibration`으로 보정된 구역을 본다. 파일이 없으면 변환 없이 기존 응답 그대로다. 방식·한계·합의할 질문은 `docs/map-coordinate-proposal.md`
- 요청 종료 구분: 응답의 `releaseKind`가 `field_completed`(담당자 해제)인지 `admin_override`(관리자 강제 종료)인지, `releasedBy`·`releaseReason`·`releasedAt`으로 누가·왜·언제 종료했는지 알 수 있다. 강제 종료 `POST /admin/requests/{id}/release`는 `reason`이 필수다. FE 질문에 대한 회신은 `docs/fe-review-reply.md`

### 담당자 로그인(JWT)
- `POST /demo/api/responder/login` `{"responderId","pin"}` → `{"accessToken","expiresAt","responder"}`. 이후 담당자 API는 `Authorization: Bearer <JWT>`만 받는다. 담당자는 토큰의 `sub`로 확정되며, 공용 토큰과 `X-Responder-Id` 헤더 방식은 없다
- 환경 변수: `RIPEYE_JWT_SECRET`(32자 이상. 없으면 로그인 503, 담당자 API 401), `RIPEYE_JWT_TTL_SECONDS`(기본 43200), `RIPEYE_DEFAULT_PIN_HASH`(명단에 `pinHash`가 없는 담당자에게 적용)
- PIN은 평문으로 저장하지 않는다. PBKDF2-SHA256(12만 회, 솔트 포함) 해시를 `uv run python -m app.ripeye.hash_pin`으로 만들어 명단의 `pinHash` 또는 `RIPEYE_DEFAULT_PIN_HASH`에 넣는다. 해시가 없는 담당자는 로그인할 수 없다. `.env`에 넣을 때는 값에 `$`가 있으므로 작은따옴표로 감싼다(`RIPEYE_DEFAULT_PIN_HASH='pbkdf2_sha256$...'`). 감싸지 않으면 docker compose가 `$`를 변수로 치환해 해시가 깨진다
- 실패는 원인을 구분하지 않고 401, 같은 담당자가 5회 연속 실패하면 60초간 429(`Retry-After`)
