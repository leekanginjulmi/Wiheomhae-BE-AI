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
    """구역에 보여 줄 장면(재생 중이면 현재 프레임)이 있을 때만 판정·분석을 채운다."""
    public = state.public(zone_id)
    mine = scene
    return {
        "zoneId": zone_id,
        "closure": public["closure"],
        "observation": public["observation"],
        "assessment": mine.assessment if mine else None,
        "analysis": _analysis(mine) if mine else None,
        "request": state.request_summary(zone_id),
    }


def snapshot(state: RipeyeState) -> dict[str, Any]:
    scenes = state.bundle.scenes.values() if state.bundle else []
    shown = {z: state.zone_scene(z) for z in NUMBERED_ZONES}
    stamps = [s.capturedAt for s in shown.values() if s is not None and s.capturedAt]
    current = state.current_scene()
    return {
        "serverNow": iso(state.clock()),
        "instanceId": state.instance_id,
        "dataAt": max(stamps) if stamps else (current.capturedAt if current else None),
        "inputMode": input_mode_label(scenes),
        "zones": [zone_entry(state, z, shown[z]) for z in NUMBERED_ZONES],
    }


def detail(state: RipeyeState, zone_id: str) -> dict[str, Any]:
    mine = state.zone_scene(zone_id)
    entry = zone_entry(state, zone_id, mine)
    entry["scene"] = mine.model_dump() if mine else None
    cal = state.calibration
    entry["mapView"] = cal.map_view(zone_id, mine) if cal is not None else None
    entry["serverNow"] = iso(state.clock())
    entry["instanceId"] = state.instance_id
    return entry
