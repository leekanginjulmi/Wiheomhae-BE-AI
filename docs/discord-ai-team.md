**[BE → AI] 파도눈 결과 파일 전달 규격 (기획 변경 반영) + 번들 조립 도구**

기획이 "해운대 15구역 관리자 모니터링"으로 바뀌어서 BE 쪽 변경과 AI 팀에 부탁드릴 것을 정리했습니다. 레포: `leekanginjulmi/Wiheomhae-BE-AI` (main 반영 완료, 기존 API는 그대로이고 추가만 했습니다)

**1. 전달해 주실 파일 3개** (전부 `schemaVersion: 1`, 구조는 이전과 같습니다)
- `manifest.v1.json`: `{ "schemaVersion": 1, "frames": [ {sceneId, cameraId, capturedAt, groupId, relativeImagePath, frameWidth, frameHeight, split, zoneId(선택)} ] }`
- `rip-results.v1.json`: `{ "schemaVersion": 1, "results": [ {sceneId, cameraId, source, detections:[{bbox, score}]} ] }`
- `people-results.v1.json`: 같은 구조, detections에 `inWater`(true/false/null)와 **새 선택 필드 `dwellSeconds`**

**2. 이번에 바뀐 것**
- `zoneId` 허용값이 `"A"`, `"B"`에 더해 `"1"`~`"15"`(해운대 서→동 15구역)까지 늘었습니다. 문자열로 보내주세요. `build_bundle --zone-map`도 같은 값을 받습니다 (예: `S01=5,S02=9`)
- 사람 탐지에 `dwellSeconds`(선택, 0 이상 숫자)를 받습니다. 그 사람이 이안류 구간 안에 머문 시간(초)입니다. 기획의 "이안류 구간 안에 3초 이상 머물면 확인 요청"을 서버가 판단하는 데 씁니다
  - 값이 있고 3 미만이면 확인 요청을 만들지 않습니다
  - 값이 없으면 조건을 충족한 것으로 봅니다(지금 모의 데이터가 그렇습니다). 계산이 가능하면 꼭 넣어주세요
- 확인 요청은 `assessment`가 `REVIEW_FIRST`일 때 생깁니다(이안류 박스 안에 `inWater=true` 사람의 중심점). `RIP_SUSPECTED`는 요청을 만들지 않습니다

**3. 지켜주실 규칙** (변경 없음)
- `bbox`는 `[x1, y1, x2, y2]`, 0~1 정규화, x1<x2, y1<y2
- `source`는 `MODEL_OUTPUT`(실제 모델), `SIMULATED`(모의), `UNAVAILABLE`(결과 없음) 중 하나
- 정상 실행했는데 탐지가 없으면 `detections: []`, 결과를 못 만든 경우만 `UNAVAILABLE`
- `sceneId`와 `cameraId`가 manifest와 일치해야 결합됩니다. 결과가 없는 프레임은 `UNASSESSABLE`
- 서버 데모에는 `split: "DEMO"` 프레임만 사용합니다. 이미지는 manifest 폴더 기준 상대경로, 파일명이 겹치면 오류
- `inWater`: 입수 중 true, 백사장 false, 판단 불가 null

**4. 판정 규칙** (서버가 계산, 직접 넣을 필요 없음)
1. rip 또는 people이 `UNAVAILABLE` → `UNASSESSABLE`
2. 이안류 박스 안에 `inWater=true` 사람의 중심점 → `REVIEW_FIRST`
3. 이안류 박스 있음 → `RIP_SUSPECTED`
4. 그 외 → `NO_SIGNAL`

**5. 직접 검증하는 법**
```
uv run python -m app.ripeye.build_bundle --manifest manifest.v1.json --rip rip-results.v1.json --people people-results.v1.json --out out/ [--zone-map S01=5,S02=9]
```
위반이 있으면 전부 한 번에 출력하고 종료 코드 1, 통과하면 `out/bundle.v1.json`과 `out/assets/`가 만들어집니다. 입력 모드(전체 모의/혼합/실제)도 같이 표시됩니다.

**6. 확인 부탁드립니다** (6개)
1. **구역 매핑**: 장면(`sceneId`, 사진 한 장)이 15구역 중 어디인지 누가 정하나요? manifest의 `zoneId`로 주시면 가장 좋고, 없으면 `--zone-map`으로 제가 채웁니다
2. **3초 체류**: 사람이 이안류 박스 안에 머문 시간(`dwellSeconds`)을 사전 분석 때 계산해 주실 수 있나요?
   - 영상을 프레임 연속으로 분석하시나요, 사진 한 장씩 보시나요?
   - 계산이 어렵다면 같은 사람에게 같은 번호(`trackId`)를 붙여 주세요. 번호가 있으면 서버가 프레임 시각으로 머문 시간을 계산합니다. 지금 계약은 프레임 한 장 단위라 추적 정보가 없습니다
   - 둘 다 어렵다면 "3초 이상" 조건을 빼고 "한 프레임에서 박스 안에 있으면 요청"으로 기획을 바꿔야 합니다
3. **지도 좌표(미터)**: 기획의 확인 요청 위치는 "해변 지도 좌표(미터)"인데, 지금 `bbox`는 이미지 정규화 좌표(0~1)입니다. 이미지→해변 지도 변환(구역별 기준점 또는 변환식)을 AI 쪽에서 줄 수 있는지, 프론트가 하는지 정해야 합니다
4. **구역별 재생 데이터**: 15구역을 동시에 재생하려면 구역별·시각별 장면이 필요합니다. 구역당 장면 몇 개, 시각 간격이 어떻게 되는지 알려주세요
5. **`person_swept`(사람이 휩쓸려 빠진 것 같음)**: 기획에는 있지만 "AI는 익수를 판단하지 않는다"와 충돌합니다. AI에서 이 신호를 낼 계획이 있나요? 없으면 BE는 자동 생성하지 않고, 관제 관리자가 직접 입력하는 경우로만 두거나 삭제하겠습니다
6. **이안류 지수**: 공공데이터포털의 국립해양조사원 "이안류 지수 조회" 공식 API를 BE가 호출하려고 합니다(키는 BE에서 발급). 혹시 AI 팀이 학습한 모델로 지수를 따로 만드시나요? 그렇다면 알려 주세요. 호출 방식을 다시 정해야 합니다
