# 노션 명세 정합성 검사 (API 명세서 · 기능 명세서 ↔ 구현)

검사일 2026-12-12. 대상 노션 페이지: 위험해(海) 메인 기획, API 명세서 · 화면 전달 데이터, 구역별 데이터 상세.
구현 쪽은 로컬 서버를 실제로 띄워 응답을 받아 비교했다(추측 아님).

범례: ✅ 일치 · ⚠️ 차이(합의 필요) · ❌ 미구현 · ❓ 명세가 모호해 확인 필요

## 1. 명세서끼리 비교 (API 명세서 ↔ 기능 명세서)

| # | 항목 | API 명세서 | 기능·데이터 명세 | 판정 |
|---|---|---|---|---|
| 1 | 구역 | `A`, `B`만 유효(그 외 404) | 구역 1~15 | ⚠️ 서로 충돌. API 명세서 본문은 옛 계약이고 "변경 제안"에서만 정수 1~15를 제안 |
| 2 | 화면 범위 | 공개 구역 API는 여행객·전광판용 | 여행객·전광판 제외 | ⚠️ 공개 API가 쓰일 화면이 없음(제거 여부 합의 대기) |
| 3 | 통제 반영 확인 기준 | 폰·전광판 수신 시각 차이 측정 | 전광판 없음 | ⚠️ 기준 문구가 이전 범위 그대로 |
| 4 | 담당자 총원 | (제안) 구역당 조장 1+팀원 3 | 15×4=60, 총원 65~66 가정 | ✅ 60명은 일치, 나머지 5~6명은 미정 |
| 5 | 수신자 상태 | (제안) 전송됨→수신함→확인함 | queued, sent, received, acked | ⚠️ 3단계 vs 4단계(queued 추가) |
| 6 | 확인 요청 판정 조건 | — | "확인 우선 이상" + 3초 이상 체류 | ❓ "이상"의 기준이 판정 순서와 맞는지 불명확(아래 5번) |
| 7 | 호출 대상·전달·자동 전이 | (제안, 미확인) | "서버 계약은 확인 필요" | ⚠️ 두 문서 모두 확정 전 |

## 2. 기존 API 계약 6개 ↔ 구현 (필드·응답)

| 엔드포인트 | 명세 | 실제 응답 | 판정 |
|---|---|---|---|
| `GET /demo/health` | 본문 `{"status":"ok"}` [결정] | `{"status":"ok","instanceId":"…","startedAt":"…"}` | ⚠️ 필드 2개 추가(재시작 감지용). 본문 전체 비교하는 클라이언트는 깨짐 |
| `GET /public/zones/{id}` | `demo`, `zoneId`, `closure{status,version,confirmedAt,message}`, `observation{source,observedAt,ripIndex,waveHeightM,wavePeriodS,windSpeedMps}` | 같은 키 전부, 초기값 `UNCONFIRMED/0/null/null`, `observation.source=UNAVAILABLE` | ✅ |
| 〃 헤더·404 | `Cache-Control: no-store`, 모르는 구역 404 | `cache-control: no-store`, `{"error":"ZONE_NOT_FOUND",…}` | ✅ |
| 〃 `zoneId` 타입 | `"A"|"B"` | `"A"`, `"B"` 외에 `"1"`~`"15"`도 허용 | ⚠️ 허용값 확장(기존 A·B는 그대로) |
| `GET /admin/scene` | 미선택 시 `{"scene":null}`, 401 | 동일 | ✅ |
| `POST /admin/scene` | 200은 GET과 같은 형식, 404 없는 sceneId, 422 본문 오류, 401 | 200 `{"scene":{sceneId,cameraId,zoneId,capturedAt,mediaPath,inputMode,assessment,rip,people}}`, 404 `SCENE_NOT_FOUND`, 422 `VALIDATION_ERROR`, 401 `UNAUTHORIZED` | ✅ |
| `GET /admin/media/{filename}` | 번들이 허용한 이미지만 | 이전 단계에서 허용 목록·경로 이탈 차단 테스트 통과 | ✅ (이번 회차에 재호출은 안 함) |
| `POST /admin/zones/{id}/closure` | PUBLISH/LIFT, `expectedVersion`, 200은 공개 응답, 409에 `currentVersion`·`currentStatus` | 게시 시 `CLOSED`, version 1, `confirmedAt` UTC, message `"A구역 입수 통제 중"`. 409 `{"error":"VERSION_CONFLICT","detail":"expectedVersion 0 != current 1","currentVersion":1,"currentStatus":"CLOSED"}` | ✅ 오류 본문 예시와 글자까지 동일 |
| 오류 본문 형식 | `{"error","detail"}` [결정] | 모든 오류 동일 | ✅ |
| 장면 선택이 통제에 영향 | 없어야 함 | 장면 선택 후에도 closure 불변(테스트 통과) | ✅ |

## 3. 새로 만든 API ↔ "변경 제안" · 기능 명세

| 명세 항목 | 구현 | 판정 |
|---|---|---|
| zoneId 정수 1~15 제안 | 문자열 `"1"`~`"15"` | ⚠️ 타입 불일치. 정수로 바꾸면 A·B(문자열)와 한 필드에서 타입이 섞여 별도 결정 필요 |
| 구역 목록에 번호와 **지도 경계** 포함 | `/admin/zones` 15개 구역 상태만. 경계(sand·shoreline·sea·center) 없음 | ❌ 서버 미제공(프론트가 OSM 자료를 직접 쓰는 경우 불필요) |
| 담당자: id, role, name, onDuty | `id, role, zoneId, name, onDuty` | ✅ (+`zoneId`, 통제소 `CC-1` 1명 추가 → 총 61명) |
| 확인 요청: 요청 ID, 구역 ID | `requestId`, `zoneId` | ✅ |
| 〃 **사람 위치(지도 미터)** | 없음 | ❌ 좌표 기준 미정(AI팀 대기) |
| 〃 **이안류 구간** | 없음 | ❌ 요청에 구간 정보 없음 |
| 〃 **판정(assessment)** | 요청에는 없고 스냅샷 `assessment`에만 있음 | ⚠️ 요청 응답에 판정·자료 시각이 안 들어감 |
| 〃 **자료 시각** | 없음(`createdAt` 등 서버 시각만) | ❌ |
| 〃 상태·단계 1~3 | `status`, `stage`(생성 직후 0, 호출하면 1) | ⚠️ 호출 전 `stage: 0`은 명세 범위(1~3) 밖 |
| 종류 `person_in_rip` / `person_swept` | 둘 다 받음. 자동 생성은 `person_in_rip`만 | ✅ / `person_swept` 자동 감지는 ❌(AI팀) |
| 상태 `open→dispatched→acked→released` | 동일, `version`·`events` 포함 | ✅ |
| 수신자 상태 `queued/sent/received/acked` | 동일(`recipients[].state`) | ✅ |
| 단계: 1 구역 담당, 2 인접 ±1 조장, 3 통제소, 20초 | 동일(실서버 20.05초·40.05초 측정) | ✅ |
| 동작: 생성·dispatch·ack·release·escalate | create/dispatch/ack/release 제공, escalate는 자동(엔드포인트 없음) | ⚠️ escalate를 별도 호출로 둘지 확인 |
| 호출~해제 이력 | `events[]`(시각·이전/이후 상태·행위자·단계·메모) | ✅ |
| 응답 예시 `{"zoneId":9,"requestId":"request-1","status","stage","recipientStatus","recordedAt"}` | `zoneId`는 `"9"`(문자열), `requestId`는 `R-0001`, `recipientStatus` 대신 `recipients[]` 배열, `recordedAt` 없음 | ⚠️ 예시 모양과 다름(예시가 [미확인] 표기) |
| 근무 중인 담당자에게만 호출 | `onDuty`만 수신자, 근무 상태 변경 API 제공 | ✅ |
| 3초 이상 체류 + 확인 우선 → 자동 요청 | `REVIEW_FIRST` + `dwellSeconds ≥ 3`(값 없으면 충족으로 간주) | ⚠️ `dwellSeconds` 없음 처리가 가정 |
| 입력 모드 실제/혼합/전체 모의 | 스냅샷 `inputMode` 제공, 소스 값 `MODEL_OUTPUT/SIMULATED/UNAVAILABLE` | ✅ (번들 `inputMode`는 `ARCHIVE/SIMULATED`) |
| 통제는 사람이 호출할 때만 변경 | 요청·에스컬레이션·장면 선택은 closure 불변(테스트 통과) | ✅ |
| "안전·이상 없음" 값/문구 금지 | 응답에 해당 값 없음. 미확인은 `UNCONFIRMED`, 판정 없음은 `NO_SIGNAL` | ✅ (`NO_SIGNAL`은 신호 없음이며 안전 표시 아님 → 화면 문구 주의) |

## 4. 서버에만 있고 명세에 없는 것 (추가분)

- `GET /admin/zones`, `/admin/zones/{id}`: 15구역 스냅샷(`serverNow`, `instanceId`, `dataAt`, `inputMode`, `zones[]`)
- `GET·POST /admin/requests`, `/admin/requests/{id}`, `/dispatch`, `/release`(관리자 강제 종료)
- `GET /responder/inbox`, `POST /responder/requests/{id}/ack|release`, `POST /responder/zones/{id}/closure`
- `GET /admin/responders`, `POST /admin/responders/{id}/duty`
- 오류 코드 `FORBIDDEN`, `DUPLICATE_REQUEST` 계열 등 새 코드

## 5. 확인이 필요한 항목 (우선순위 순)

1. **판정 순서(❓)**: 시나리오 표는 구역 9를 "확인 우선 → 이안류 의심"으로 적어 의심이 더 강한 단계처럼 읽힌다. 구현은 API 명세 §4대로 "이안류 박스 안에 사람 → `REVIEW_FIRST`, 박스만 있음 → `RIP_SUSPECTED`"이다. 문구가 같은 뜻인지 AI팀·기획 확인 필요.
2. **zoneId 타입**: 정수 1~15 제안 vs 현재 문자열. 프론트가 어느 쪽을 기대하는지.
3. **확인 요청 응답에 넣을 필드**: 사람 위치, 이안류 구간, 판정, 자료 시각(AI팀 데이터 필요).
4. `/demo/health` 본문: `{"status":"ok"}`만 허용하는 클라이언트가 있는지(없으면 현행 유지).
5. 호출 전 `stage: 0`을 허용할지, `null`로 바꿀지.
6. 응답 예시(`request-1`, `recipientStatus`, `recordedAt`)를 계약으로 볼지.
7. API 명세서 본문을 새 흐름 기준으로 갱신(현재 옛 A/B 계약과 "변경 제안"이 한 페이지에 섞여 있음).

## 6. 이번 검사에서 확인하지 못한 것

- 노션의 "데이터 구조 · 번들 스키마" 표와 `GET /admin/media/{filename}`, 닫힘 요청 본문 상세는 본문 추출이 일부 잘려 이번에 글자 단위로 재대조하지 못했다. 이 부분은 이전 단계 테스트(명세 §6 호출 순서 10단계 PASS)로 갈음한다.
- 노션에는 쓰지 않았다(게스트 권한). 위 표는 로컬 문서로만 저장했다.
