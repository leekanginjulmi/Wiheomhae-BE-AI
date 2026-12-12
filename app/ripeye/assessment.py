"""판정 규칙(명세 §4)과 입력 모드 요약."""

from collections import Counter
from collections.abc import Iterable

from app.ripeye.bundle import PeopleGroup, RipGroup, Scene


def center(bbox: list[float]) -> tuple[float, float]:
    return (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2


def contains(box: list[float], point: tuple[float, float]) -> bool:
    """경계 위의 점도 박스 안으로 본다(확인 순서를 앞당기는 쪽이 안전하다)."""
    x, y = point
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def compute_assessment(rip: RipGroup, people: PeopleGroup) -> str:
    """위에서부터 적용한다.

    1. 필요한 모델 결과 누락(source가 UNAVAILABLE) → UNASSESSABLE. 정상 탐지의 빈 배열은 해당 아님
    2. 이안류 박스 안에 inWater=true 사람의 중심점 → REVIEW_FIRST
    3. 이안류 박스 있음 → RIP_SUSPECTED
    4. 그 외 → NO_SIGNAL
    """
    if rip.source == "UNAVAILABLE" or people.source == "UNAVAILABLE":
        return "UNASSESSABLE"
    if not rip.detections:
        return "NO_SIGNAL"
    for person in people.detections:
        if person.inWater is True and any(
            contains(r.bbox, center(person.bbox)) for r in rip.detections
        ):
            return "REVIEW_FIRST"
    return "RIP_SUSPECTED"


def assessment_violations(scene: Scene) -> str | None:
    """번들 값이 규칙과 다르면 설명을 돌려준다. 데이터로 알 수 없는 사유(시야 불량)의
    수동 UNASSESSABLE은 허용한다."""
    expected = compute_assessment(scene.rip, scene.people)
    if scene.assessment == expected or scene.assessment == "UNASSESSABLE":
        return None
    return f"assessment is {scene.assessment} but detections imply {expected}"


def source_counts(scenes: Iterable[Scene]) -> tuple[Counter[str], Counter[str]]:
    rip: Counter[str] = Counter()
    people: Counter[str] = Counter()
    for s in scenes:
        rip[s.rip.source] += 1
        people[s.people.source] += 1
    return rip, people


def input_mode_label(scenes: Iterable[Scene]) -> str:
    """명세 §4 입력 모드: 실제 / 혼합 / 전체 모의."""
    rip, people = source_counts(list(scenes))
    rip_real, people_real = rip["MODEL_OUTPUT"] > 0, people["MODEL_OUTPUT"] > 0
    if rip_real and people_real:
        return "실제"
    if rip_real or people_real:
        return "혼합"
    return "전체 모의"
