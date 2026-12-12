# 해운대 GLORY 사전 분석 시연 자료

해운대 GLORY 카메라의 2019년 8월 16일 보관 영상 3장을 시연용 4번 구역에 배치했다. `zoneId: "4"`는 재생 시연에서 사용하는 구역 번호다. 아래 촬영 시각은 원본 파일명에 기록된 한국 표준시다.

| 장면 ID | 촬영 시각(KST) | 입수객 결과 | 관리자 판정 |
| --- | --- | --- | --- |
| `GLORY-20190816-130445` | 13:04:45 | 이안류 박스 내 탐지 0건, `MODEL_OUTPUT` | `RIP_SUSPECTED` |
| `GLORY-20190816-130615` | 13:06:15 | 수역 내 후보 2건, `MODEL_OUTPUT` | `REVIEW_FIRST` |
| `GLORY-20190816-130728` | 13:07:28 | 결과 미제공 시나리오, `UNAVAILABLE` | `UNASSESSABLE` |

이안류 박스는 AI 1의 24에폭 `best.pt` 결과다. 체크포인트 커밋은 `8b4167541d6d99017ae8cb551da9b60d6105e623`이다. 입수객 결과는 기존 `water-person.pt`로 이안류 박스 안을 분석한 결과다. 두 모델의 신뢰도 임계값은 0.25이며, 입수객 탐지에는 160px 타일과 320px 모델 입력을 사용했다.

입수객 박스의 중심점이 기존 장면별 수역 다각형에 포함된 경우만 전달했다. 13:06:15 장면은 모델 후보 3건 중 수역 밖 1건을 제외한 2건이다. 두 후보의 `dwellSeconds`는 `null`이다.

## 번들 조립

저장소 루트에서 실행한다. `SOURCE_DIR`에 팀에서 사용하는 보관 자료의 GLORY 폴더를 지정한다. `images.sha256`으로 매니페스트와 정확히 대응하는 JPEG인지 확인한다.

```bash
SOURCE_DIR="/path/to/harvest/GLORY"
REPLAY_DIR="$(mktemp -d)"
mkdir "$REPLAY_DIR/images"
cp fixtures/haeundae-replay/{manifest.v1.json,rip-results.v1.json,people-results.v1.json,images.sha256} "$REPLAY_DIR/"
cp "$SOURCE_DIR"/HD_GLORY_20190816_{130445,130615,130728}.jpg "$REPLAY_DIR/images/"
(cd "$REPLAY_DIR" && shasum -a 256 -c images.sha256)
```

세 이미지가 모두 `OK`면 조립한다.

```bash
uv run python -m app.ripeye.build_bundle \
  --manifest "$REPLAY_DIR/manifest.v1.json" \
  --rip "$REPLAY_DIR/rip-results.v1.json" \
  --people "$REPLAY_DIR/people-results.v1.json" \
  --out "$REPLAY_DIR/out"
uv run python -m app.ripeye.check_bundle "$REPLAY_DIR/out/bundle.v1.json"
```

검사 결과는 장면 3개와 이미지 3개다. 이안류 출처는 `MODEL_OUTPUT=3`, 입수객 출처는 `MODEL_OUTPUT=2`, `UNAVAILABLE=1`이다. 관리자 API에서 세 장면을 선택하는 방법은 아래 문서의 장면 ID를 이 표의 값으로 바꿔 사용한다. [관리자 API 시연 절차](../../docs/water-person-replay.md)
