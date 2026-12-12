"""관리자 화면용 구역 조회: 15구역 스냅샷과 구역 상세 (기획 검토 문서 1번)."""

from typing import Any

from app.ripeye.assessment import center, contains, input_mode_label
from app.ripeye.bundle import Scene
from app.ripeye.state import NUMBERED_ZONES, RipeyeState, iso


def _people_in_rip(scene: Scene) -> int:
    boxes = [r.bbox for r in scene.rip.detections]
    return sum(
        1
        for p in scene.people.detections
        if p.inWater is True and any(contains(b, center(p.bbox)) for b in boxes)
    )


def _analysis(scene: Scene) -> dict[str, Any]:
    return {
        "ripSource": scene.rip.source,
        "peopleSource": scene.people.source,
        "ripBoxes": len(scene.rip.detections),
        "people": len(scene.people.detections),
        "peopleInRip": _people_in_rip(scene),
    }


def zone_entry(state: RipeyeState, zone_id: str, scene: Scene | None) -> dict[str, Any]:
    """선택된 장면이 이 구역의 것일 때만 판정·분석을 채운다."""
    public = state.public(zone_id)
    mine = scene if scene is not None and scene.zoneId == zone_id else None
    return {
        "zoneId": zone_id,
        "closure": public["closure"],
        "observation": public["observation"],
        "assessment": mine.assessment if mine else None,
        "analysis": _analysis(mine) if mine else None,
        "request": state.request_summary(zone_id),
    }


def snapshot(state: RipeyeState) -> dict[str, Any]:
    scene = state.current_scene()
    scenes = state.bundle.scenes.values() if state.bundle else []
    return {
        "serverNow": iso(state.clock()),
        "instanceId": state.instance_id,
        "dataAt": scene.capturedAt if scene else None,
        "inputMode": input_mode_label(scenes),
        "zones": [zone_entry(state, z, scene) for z in NUMBERED_ZONES],
    }


def detail(state: RipeyeState, zone_id: str) -> dict[str, Any]:
    scene = state.current_scene()
    entry = zone_entry(state, zone_id, scene)
    mine = scene if scene is not None and scene.zoneId == zone_id else None
    entry["scene"] = mine.model_dump() if mine else None
    entry["serverNow"] = iso(state.clock())
    entry["instanceId"] = state.instance_id
    return entry
