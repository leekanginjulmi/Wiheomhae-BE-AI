# AI 2 사전 분석 재생 시연

해운대 보관 CCTV 프레임 세 장을 조립한 뒤 4번 구역에서 차례로 선택한다. 실제 입수객 모델 출력과 모의 이안류 박스를 함께 사용하므로 관리자 스냅샷은 입력 모드를 `혼합`으로 표시한다. 구역 번호는 시연용으로 지정했다.

## 1. 시연 입력 준비

[입수객 추론 및 결과 전달](water-person-inference.md)의 매니페스트·인덱스 형식을 사용한다. 각 프레임에 원본 크기, `sceneId`, `cameraId`, `capturedAt`, `split: "DEMO"`, `zoneId: "4"`를 기록한다.

| 장면 ID | 입수객 입력 | 이안류 입력 |
| --- | --- | --- |
| `AI2-CANDIDATE` | 추론이 반환한 입수객 후보 박스 한 개 | 후보 박스의 중심점을 포함하는 모의 박스 |
| `AI2-EMPTY` | 추론 성공, `detections: []` | 모의 박스 |
| `AI2-UNAVAILABLE` | 인덱스 `resultPath: null` | 모의 박스 |

이안류 파일 `rip-results.v1.json`은 `schemaVersion: 1`과 `results` 배열을 사용한다. 각 행의 `sceneId`와 `cameraId`는 매니페스트와 맞추고, 모의 박스는 `source: "SIMULATED"`와 원본 기준 정규화 `bbox`로 표시한다. 0건은 성공한 추론의 결과다. 판독 불가 장면은 결과를 제공하지 않는 상황을 시연한다.

## 2. 번들 조립과 실행

저장소 루트에서 실행한다. `REPLAY_DIR`을 입력 파일과 원본 프레임이 들어 있는 폴더로 지정한다.

```bash
export REPLAY_DIR="$PWD/replay-work"
uv run python -m ai.water_person.export_people \
  --manifest "$REPLAY_DIR/manifest.v1.json" \
  --index "$REPLAY_DIR/inference-index.v1.json" \
  --out "$REPLAY_DIR/people-results.v1.json"

uv run python -m app.ripeye.build_bundle \
  --manifest "$REPLAY_DIR/manifest.v1.json" \
  --rip "$REPLAY_DIR/rip-results.v1.json" \
  --people "$REPLAY_DIR/people-results.v1.json" \
  --out "$REPLAY_DIR/out"

uv run python -m app.ripeye.check_bundle "$REPLAY_DIR/out/bundle.v1.json"
```

검사에서 `3 scenes, 3 images`, `rip SIMULATED=3`, `people MODEL_OUTPUT=2 UNAVAILABLE=1`을 확인한다. API 서버는 시작할 때 번들을 읽는다. 매니페스트나 결과를 바꾼 경우 번들을 다시 조립하고 서버를 재시작한다.

```bash
export RIPEYE_ADMIN_TOKEN=ai2-local-demo
export RIPEYE_BUNDLE_PATH="$REPLAY_DIR/out/bundle.v1.json"
uv run uvicorn app.main:app --host 127.0.0.1 --port 8001 --workers 1
```

## 3. 세 장면 확인

다른 터미널에서 다음을 실행한다. 첫 명령에서 `sceneId`를 `AI2-CANDIDATE`, `AI2-EMPTY`, `AI2-UNAVAILABLE` 순으로 바꾼다.

```bash
export RIPEYE_ADMIN_TOKEN=ai2-local-demo
curl -fsS -X POST http://127.0.0.1:8001/demo/api/admin/scene \
  -H "Authorization: Bearer $RIPEYE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"sceneId":"AI2-CANDIDATE"}'
curl -fsS http://127.0.0.1:8001/demo/api/admin/zones \
  -H "Authorization: Bearer $RIPEYE_ADMIN_TOKEN"
curl -fsS http://127.0.0.1:8001/demo/api/admin/zones/4 \
  -H "Authorization: Bearer $RIPEYE_ADMIN_TOKEN"
```

| 장면 ID | `assessment` | `analysis.peopleSource` | `analysis.people` | `analysis.peopleInRip` |
| --- | --- | --- | ---: | ---: |
| `AI2-CANDIDATE` | `REVIEW_FIRST` | `MODEL_OUTPUT` | 1 | 1 |
| `AI2-EMPTY` | `RIP_SUSPECTED` | `MODEL_OUTPUT` | 0 | 0 |
| `AI2-UNAVAILABLE` | `UNASSESSABLE` | `UNAVAILABLE` | 0 | 0 |

목록의 4번 구역과 상세의 판정·집계가 같은지 확인한다. 상세의 `scene.capturedAt`, `scene.people.detections`와 인증된 `GET /demo/api/admin/media/{mediaPath}`를 사용해 CCTV 프레임에 박스를 표시할 수 있다. 박스는 원본 이미지에 대한 0~1 좌표이며, 3D 지도 좌표는 구역별 보정이 있는 경우에 `mapView`에서 받는다.

판독 불가 화면 문구는 `assessment`와 `peopleSource`를 따른다. 표의 마지막 두 장면은 모두 숫자가 0이므로 건수만 읽으면 두 상태를 구분할 수 없다. `AI2-CANDIDATE`에서 체류 시간은 `null`이며, `GET /demo/api/admin/requests?zoneId=4`의 `requests`는 빈 배열이다.

## 검증 기록과 화면 확인

로컬 Uvicorn에서 확대 이어학습 후보의 실제 GLORY CCTV 추론을 위 흐름으로 검증했다. 추론은 CPU, 타일 320px, 입력 640px, 타일 겹침 20%, 신뢰도 0.57로 실행했다. 이는 연결 확인용 설정이다.

- 후보 1건(09:02:05), 탐지 0건(09:08:33), 결과 미제공(09:10:01) 장면의 목록과 상세가 표와 일치했다. 세 이미지 요청 모두 HTTP 200이었고 자동 요청은 0건이었다.
- 프론트엔드 `develop`의 `e084c93`과 초기 설정 브랜치의 `a3c462e`에서 실행 가능한 관리자 화면과 3D 지도를 확인할 수 없었다. 화면 연결은 확인 필요 상태다.
- 관리자 빌드가 준비되면 `admin.html`이 있는 디렉터리를 `RIPEYE_WEB_DIR`로 지정해 서버를 실행한다. `/demo/admin.html`을 열어 위 순서대로 장면을 선택하고, 4번 구역의 판정·출처와 CCTV 오버레이를 목록·상세 응답과 대조한다. `mapView` 표시 점검에는 4번 구역 보정 파일을 사용한다.
