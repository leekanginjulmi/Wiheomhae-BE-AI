**[BE → AI] 파도눈 결과 파일 전달 규격 + 번들 조립 도구**

BE 쪽 준비가 끝나서, AI 결과를 서버에 올리는 방법 공유드립니다. 레포: `leekanginjulmi/Wiheomhae-BE-AI` (main 머지 완료)

**1. 전달해 주실 파일 3개** (전부 `schemaVersion: 1`)
- `manifest.v1.json`: `{ "schemaVersion": 1, "frames": [ {sceneId, cameraId, capturedAt, groupId, relativeImagePath, frameWidth, frameHeight, split, zoneId(선택)} ] }`
- `rip-results.v1.json`: `{ "schemaVersion": 1, "results": [ {sceneId, cameraId, source, detections:[{bbox, score}]} ] }`
- `people-results.v1.json`: 같은 구조, detections에 `inWater`(true/false/null) 추가

**2. 지켜주실 규칙**
- `bbox`는 `[x1, y1, x2, y2]`, 0~1 정규화, x1<x2, y1<y2
- `source`는 `MODEL_OUTPUT`(실제 모델), `SIMULATED`(모의), `UNAVAILABLE`(결과 없음) 중 하나
- 정상 실행했는데 탐지가 없으면 `detections: []`, 결과를 못 만든 경우만 `UNAVAILABLE`
- `sceneId`와 `cameraId`가 manifest와 일치해야 결합됩니다. 결과가 없는 프레임은 `UNASSESSABLE`로 처리
- 서버 데모에는 `split: "DEMO"` 프레임만 사용합니다
- 이미지는 manifest 폴더 기준 상대경로. 파일명이 겹치면 오류입니다
- `inWater`: 입수 중 true, 백사장 false, 판단 불가 null

**3. 판정 규칙 (서버가 계산, 직접 넣을 필요 없음)**
1. rip 또는 people이 `UNAVAILABLE` → `UNASSESSABLE`
2. 이안류 박스 안에 `inWater=true` 사람의 중심점 → `REVIEW_FIRST`
3. 이안류 박스 있음 → `RIP_SUSPECTED`
4. 그 외 → `NO_SIGNAL`

**4. 직접 검증하는 법**
```
uv run python -m app.ripeye.build_bundle --manifest manifest.v1.json --rip rip-results.v1.json --people people-results.v1.json --out out/ [--zone-map S01=A,S02=B]
```
위반이 있으면 전부 한 번에 출력하고 종료 코드 1, 통과하면 `out/bundle.v1.json`과 `out/assets/`가 만들어집니다. 입력 모드(전체 모의/혼합/실제)도 같이 표시됩니다.

**5. 확인 부탁드립니다**
- 명세에 파일 최상위 구조가 없어서 위처럼 `frames[]`, `results[]`로 정했습니다. 다르게 만들고 계시면 알려주세요
- manifest에 `zoneId`가 없으면 `--zone-map`으로 보완합니다. 구역(A/B)은 누가 정하나요?
- 실제 이안류 지수 API 키·응답 형식은 아직 못 받았습니다. 전달 가능 시점 알려주세요
