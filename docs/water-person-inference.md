# 입수객 추론 및 결과 전달

## 이안류 ROI를 이용한 2단계 시연

저장소의 가중치와 고정 카메라 마스크를 사용해 사전 저장된 프레임을 분석한다.
`manifest.v1.json`의 이미지 경로는 매니페스트 폴더 안의 상대 경로여야 하며,
카메라 ID는 `GLORY`, `PARA2`, `SEAC1` 중 하나이고 이미지 크기는 1920×1080이어야 한다.

```bash
uv pip install --python .venv/bin/python -r ai/water_person/requirements.txt
uv run --no-sync python -m ai.water_person.pipeline --manifest work/manifest.v1.json \
  --rip-out work/rip-results.v1.json --people-out work/people-results.v1.json
uv run --no-sync python -m app.ripeye.build_bundle --manifest work/manifest.v1.json \
  --rip work/rip-results.v1.json --people work/people-results.v1.json --out work/bundle
```

이안류 모델의 신뢰도는 0.25, 입수객 모델은 0.50이다. 이안류 박스를 160px 타일로 잘라 320px 입력으로 탐지하고, 원본 좌표로 복원한 사람 박스의 하단 중앙점이 해당 카메라의 바다 폴리곤 안이나 경계에 있을 때 유지한다. 폴리곤은 고정된 구도에 대한 임시 추정이며 카메라 이동이나 조위 변화에 검토가 필요하다. 미지원 카메라나 크기가 맞지 않는 장면은 `UNAVAILABLE`로 표시한다. 미검출은 사람이 없다는 증거가 아니다.

아래 내용은 수역 사각형을 직접 지정하는 기존 단일 단계 도구의 사용법이다.

저장소 루트에서 실행한다. CCTV 원본 JPEG 또는 PNG, 장면별 수역 사각형, `water_person` 클래스를 가진 로컬 `.pt` 가중치가 필요하다. 가중치 상태는 [모델 문서](water-person-model.md)에서 확인한다.

## 1. 원본 프레임 추론

```bash
uv sync --locked
uv pip install --python .venv/bin/python -r ai/water_person/requirements.txt

uv run --no-sync python -m ai.water_person.cli work/S01.jpg \
  --weights work/water-person.pt --roi 0 300 1400 630 \
  > work/S01.json
```

`work/`는 예시 작업 폴더다. `--roi`는 원본 이미지의 `x1 y1 x2 y2` 픽셀 좌표다. 예시 숫자 대신 카메라·장면에 맞게 수역을 지정한다. 기본값은 CPU, 320px 타일, 모델 입력 320px, 타일 겹침 20%, 신뢰도 0.25, 중복 제거 IoU 0.55다. 타일에서 검출한 박스는 원본 픽셀 좌표로 복원한다.

`work/S01.json`의 형식 예시는 다음과 같다.

```json
{
  "width": 1920,
  "height": 1080,
  "detections": [{"bbox": [720, 405, 744, 432], "score": 0.86}]
}
```

## 2. 장면 정보와 결과 연결

`work/manifest.v1.json`에 장면 정보, 원본 크기, 이미지 상대 경로를 기록한다. 해운대 구역 번호는 문자열 `"1"`부터 `"15"`까지 사용한다.

```json
{
  "schemaVersion": 1,
  "frames": [
    {
      "sceneId": "S01",
      "cameraId": "CAM1",
      "capturedAt": "2019-06-07T09:02:48+09:00",
      "groupId": "G01",
      "relativeImagePath": "S01.jpg",
      "frameWidth": 1920,
      "frameHeight": 1080,
      "split": "DEMO",
      "zoneId": "4"
    }
  ]
}
```

`work/inference-index.v1.json`에는 추론 JSON의 경로를 적는다. `resultPath`는 인덱스가 있는 디렉터리 기준이다.

```json
{
  "schemaVersion": 1,
  "results": [{"sceneId": "S01", "cameraId": "CAM1", "resultPath": "S01.json"}]
}
```

```bash
uv run --no-sync python -m ai.water_person.export_people \
  --manifest work/manifest.v1.json --index work/inference-index.v1.json \
  --out work/people-results.v1.json
```

## 3. 백엔드에 전달

`people-results.v1.json`의 `bbox`는 원본의 가로·세로 픽셀 수로 나눈 0~1 범위의 `[x1, y1, x2, y2]`다. 위 예시에서 내보낸 파일은 다음과 같다.

```json
{
  "schemaVersion": 1,
  "results": [
    {
      "sceneId": "S01",
      "cameraId": "CAM1",
      "source": "MODEL_OUTPUT",
      "detections": [
        {"bbox": [0.375, 0.375, 0.3875, 0.4], "score": 0.86, "inWater": true, "dwellSeconds": null}
      ]
    }
  ]
}
```

- 추론이 성공하고 후보가 0건이면 `MODEL_OUTPUT`에 `detections: []`를 기록한다.
- 판독할 수 없는 장면은 인덱스의 `resultPath`를 `null`로 두거나 인덱스에서 생략한다. 내보낸 장면은 `UNAVAILABLE`과 `detections: []`로 기록된다. 해당 파일이 손상됐거나 장면·카메라·이미지 크기가 맞지 않으면 변환이 오류로 종료된다.
- `inWater: true`는 입수객 모델이 표시한 후보를 뜻한다. 단일 사진에서 체류 시간이 확인되지 않으므로 `dwellSeconds`는 `null`이다.
- 백엔드에 `manifest.v1.json`과 `people-results.v1.json`을 함께 전달한다. 번들 조립 시 매니페스트의 `capturedAt`과 `zoneId`를 사용한다.
