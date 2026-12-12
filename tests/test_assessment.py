import pytest

from app.ripeye.assessment import (
    assessment_violations,
    compute_assessment,
    input_mode_label,
)
from app.ripeye.bundle import PeopleGroup, RipGroup, Scene

RIP = [0.4, 0.3, 0.6, 0.7]  # 중심 (0.5, 0.5)


def rip(*boxes, source="SIMULATED"):
    return RipGroup(source=source, detections=[{"bbox": b, "score": None} for b in boxes])


def people(*items, source="SIMULATED"):
    return PeopleGroup(
        source=source,
        detections=[{"bbox": b, "score": None, "inWater": w} for b, w in items],
    )


def person_at(cx, cy, in_water=True, half=0.01):
    return ([cx - half, cy - half, cx + half, cy + half], in_water)


UNAVAIL = {"source": "UNAVAILABLE"}


@pytest.mark.parametrize(
    ("r", "p", "expected"),
    [
        # 1. 모델 결과 누락
        (RipGroup(source="UNAVAILABLE", detections=[]), people(), "UNASSESSABLE"),
        (rip(RIP), PeopleGroup(source="UNAVAILABLE", detections=[]), "UNASSESSABLE"),
        # 정상 탐지의 빈 배열은 누락이 아니다
        (rip(), people(), "NO_SIGNAL"),
        # 4. 이안류 박스 없음 (사람이 있어도)
        (rip(), people(person_at(0.5, 0.5)), "NO_SIGNAL"),
        # 3. 이안류 박스만 / 사람 0건 / 백사장 사람 / 박스 밖 / 판단 보류(null)
        (rip(RIP), people(), "RIP_SUSPECTED"),
        (rip(RIP), people(person_at(0.5, 0.5, False)), "RIP_SUSPECTED"),
        (rip(RIP), people(person_at(0.9, 0.9, True)), "RIP_SUSPECTED"),
        (rip(RIP), people(person_at(0.5, 0.5, None)), "RIP_SUSPECTED"),
        # 2. 박스 안 입수객
        (rip(RIP), people(person_at(0.5, 0.5, True)), "REVIEW_FIRST"),
        # 여러 탐지 중 하나만 안에 있어도
        (rip(RIP), people(person_at(0.9, 0.9), person_at(0.45, 0.4)), "REVIEW_FIRST"),
        (rip([0.0, 0.0, 0.1, 0.1], RIP), people(person_at(0.5, 0.5)), "REVIEW_FIRST"),
    ],
)
def test_rules(r, p, expected):
    assert compute_assessment(r, p) == expected


@pytest.mark.parametrize(
    ("cx", "cy", "expected"),
    [
        (0.4, 0.5, "REVIEW_FIRST"),  # 왼쪽 경계 위
        (0.6, 0.7, "REVIEW_FIRST"),  # 오른쪽 아래 모서리
        (0.399, 0.5, "RIP_SUSPECTED"),  # 경계 바로 밖
        (0.5, 0.701, "RIP_SUSPECTED"),
    ],
)
def test_center_point_boundary(cx, cy, expected):
    p = people(person_at(cx, cy, half=0.005))
    assert compute_assessment(rip(RIP), p) == expected


def scene(assessment, r, p):
    return Scene(
        sceneId="X",
        cameraId="C",
        zoneId="A",
        inputMode="SIMULATED",
        assessment=assessment,
        rip=r,
        people=p,
    )


def test_violation_detects_mismatch_and_allows_manual_unassessable():
    r, p = rip(RIP), people(person_at(0.5, 0.5))
    assert assessment_violations(scene("REVIEW_FIRST", r, p)) is None
    assert "imply REVIEW_FIRST" in assessment_violations(scene("NO_SIGNAL", r, p))
    assert "imply REVIEW_FIRST" in assessment_violations(scene("RIP_SUSPECTED", r, p))
    # 시야 불량 등 데이터로 알 수 없는 사유의 수동 UNASSESSABLE은 허용
    assert assessment_violations(scene("UNASSESSABLE", r, p)) is None
    # 반대로 모델 결과가 없는데 다른 값이면 위반
    gone = RipGroup(source="UNAVAILABLE", detections=[])
    assert assessment_violations(scene("RIP_SUSPECTED", gone, p)) is not None


@pytest.mark.parametrize(
    ("rip_src", "people_src", "label"),
    [
        ("SIMULATED", "SIMULATED", "전체 모의"),
        ("UNAVAILABLE", "UNAVAILABLE", "전체 모의"),
        ("MODEL_OUTPUT", "SIMULATED", "혼합"),
        ("SIMULATED", "MODEL_OUTPUT", "혼합"),
        ("MODEL_OUTPUT", "MODEL_OUTPUT", "실제"),
    ],
)
def test_input_mode_label(rip_src, people_src, label):
    s = scene(
        "NO_SIGNAL",
        RipGroup(source=rip_src, detections=[]),
        PeopleGroup(source=people_src, detections=[]),
    )
    assert input_mode_label([s]) == label
