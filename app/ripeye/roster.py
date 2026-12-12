"""담당자 명단과 호출 대상 계산 (기획 검토 문서 4번).

이름·연락처 같은 개인정보는 두지 않는다. name은 직책 표기다.
구역별 인원은 기획에서 [미확인] 가정값(조장 1·팀원 3)이다.
"""

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ripeye.bundle import ZoneId
from app.ripeye.state import NUMBERED_ZONES

log = logging.getLogger("ripeye.roster")

FIXTURE_ROSTER = Path(__file__).resolve().parents[2] / "fixtures" / "roster.v1.json"

Role = Literal["조장", "팀원", "통제소"]


class Responder(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    role: Role
    zoneId: ZoneId | None = None
    name: str = Field(min_length=1)
    onDuty: bool
    pinHash: str | None = Field(
        default=None, pattern=r"^pbkdf2_sha256\$\d{1,7}\$[0-9a-f]{16,128}\$[0-9a-f]{64}$"
    )


class RosterFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal[1]
    responders: list[Responder]


@dataclass(frozen=True)
class Roster:
    responders: dict[str, Responder]
    # 근무 상태는 시연 중 바뀔 수 있어 읽기·쓰기를 같은 락으로 보호한다.
    _lock: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False)

    def plan(self, zone_id: str) -> list[tuple[int, Responder]]:
        """(단계, 담당자) 목록. 1=구역 근무자, 2=인접 구역(±1) 조장, 3=통제소."""
        out: list[tuple[int, Responder]] = []
        neighbors = self.neighbors(zone_id)
        with self._lock:
            for r in self.responders.values():
                if not r.onDuty:
                    continue
                if r.role != "통제소" and r.zoneId == zone_id:
                    out.append((1, r))
                elif r.role == "조장" and r.zoneId in neighbors:
                    out.append((2, r))
                elif r.role == "통제소":
                    out.append((3, r))
        return sorted(out, key=lambda x: (x[0], x[1].id))

    def set_duty(self, responder_id: str, on_duty: bool) -> tuple[Responder, bool]:
        """(담당자, 값이 바뀌었는지). 없는 id는 KeyError."""
        with self._lock:
            r = self.responders[responder_id]
            changed = r.onDuty != on_duty
            r.onDuty = on_duty
            return r.model_copy(), changed

    def overview(self) -> dict:
        """토큰을 뺀 전체 목록과 구역별 근무 인원."""
        with self._lock:
            people = [r.model_dump(exclude={"pinHash"}) for r in self.responders.values()]
        by_zone = {z: {"onDuty": 0, "total": 0} for z in NUMBERED_ZONES}
        center = {"onDuty": 0, "total": 0}
        for r in people:
            bucket = center if r["role"] == "통제소" else by_zone.get(r["zoneId"])
            if bucket is None:
                continue
            bucket["total"] += 1
            bucket["onDuty"] += 1 if r["onDuty"] else 0
        return {"responders": people, "dutyByZone": by_zone, "controlCenter": center}

    @staticmethod
    def neighbors(zone_id: str) -> tuple[str, ...]:
        if zone_id not in NUMBERED_ZONES:
            return ()
        n = int(zone_id)
        return tuple(str(i) for i in (n - 1, n + 1) if 1 <= i <= 15)


def validate_roster(path: Path) -> tuple[Roster | None, list[str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        return None, [f"cannot read {path}: {e}"]
    except ValueError as e:
        return None, [f"invalid JSON: {e}"]
    try:
        parsed = RosterFile.model_validate(raw)
    except ValidationError as e:
        return None, [f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}" for x in e.errors()]
    errors: list[str] = []
    seen: set[str] = set()
    for i, r in enumerate(parsed.responders):
        if r.id in seen:
            errors.append(f"responders.{i}.id: duplicate id {r.id}")
        seen.add(r.id)
        if r.role != "통제소" and r.zoneId is None:
            errors.append(f"responders.{i}.zoneId: required for role {r.role}")
    if errors:
        return None, errors
    return Roster({r.id: r for r in parsed.responders}), []


def load_roster(configured: str | None) -> Roster | None:
    """RIPEYE_ROSTER_PATH → 검증 실패 시 fixtures 모의 명단 → 둘 다 불가면 None."""
    candidates = [Path(configured)] if configured else []
    candidates.append(FIXTURE_ROSTER)
    for i, path in enumerate(candidates):
        roster, errors = validate_roster(path)
        if roster is None:
            log.error(
                "roster invalid: %s (%d violations)\n  - %s",
                path,
                len(errors),
                "\n  - ".join(errors),
            )
            continue
        if configured and i > 0:
            log.error("using fixture roster instead of %s", configured)
        log.info("roster loaded: %s (%d responders)", path, len(roster.responders))
        return roster
    return None
