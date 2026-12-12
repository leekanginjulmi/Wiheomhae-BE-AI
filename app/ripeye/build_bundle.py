"""AI 결과(manifest·rip·people)를 bundle.v1.json과 assets/로 조립한다 (명세 §4, §5).

uv run python -m app.ripeye.build_bundle --manifest manifest.v1.json \
    --rip rip-results.v1.json --people people-results.v1.json --out out/ [--zone-map S01=A,S02=B] \
    [--interval 3] [--no-playbacks]

입력은 모두 schemaVersion 1. 결과가 없는 프레임은 그 그룹을 UNAVAILABLE로 두어
UNASSESSABLE이 된다.
구역마다 장면이 2개 이상이면 playbacks를 만든다: capturedAt(촬영 시각) 오름차순,
capturedAt이 없는 장면은 뒤에 매니페스트 순서대로 붙는다. 표시 간격은 --interval(기본 3초).
조립한 번들은 서버와 같은 검사(validate_file)를 통과해야만 저장한다.
"""

import argparse
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ripeye.assessment import compute_assessment
from app.ripeye.bundle import (
    PeopleGroup,
    PersonDetection,
    RipDetection,
    RipGroup,
    Source,
    ZoneId,
    validate_file,
)
from app.ripeye.state import ZONES

Split = Literal["TRAIN", "DEV", "EVAL", "DEMO"]


class Frame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sceneId: str = Field(min_length=1)
    cameraId: str = Field(min_length=1)
    capturedAt: str | None = None
    groupId: str
    relativeImagePath: str = Field(min_length=1)
    frameWidth: int = Field(gt=0)
    frameHeight: int = Field(gt=0)
    split: Split
    zoneId: ZoneId | None = None


class Manifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal[1]
    frames: list[Frame]


class RipResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sceneId: str
    cameraId: str
    source: Source
    detections: list[RipDetection]


class PeopleResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sceneId: str
    cameraId: str
    source: Source
    detections: list[PersonDetection]


class RipResults(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal[1]
    results: list[RipResult]


class PeopleResults(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal[1]
    results: list[PeopleResult]


def _load[M: BaseModel](path: Path, model: type[M], label: str, errors: list[str]) -> M | None:
    try:
        return model.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except OSError as e:
        errors.append(f"{label}: cannot read {path}: {e}")
    except ValueError as e:
        if isinstance(e, ValidationError):
            errors += [
                f"{label}: {'.'.join(str(p) for p in x['loc'])}: {x['msg']}" for x in e.errors()
            ]
        else:
            errors.append(f"{label}: invalid JSON: {e}")
    return None


def _index[R: (RipResult, PeopleResult)](
    results: list[R], valid_ids: set[str], label: str, errors: list[str]
) -> dict[str, R]:
    out: dict[str, R] = {}
    for r in results:
        if r.sceneId not in valid_ids:
            errors.append(f"{label}: result for unknown sceneId {r.sceneId} (not in manifest)")
        elif r.sceneId in out:
            errors.append(f"{label}: duplicate result for sceneId {r.sceneId}")
        else:
            out[r.sceneId] = r
    return out


def _captured_key(value: str | None, sid: str, errors: list[str]) -> datetime | None:
    if value is None:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{sid}: capturedAt is not ISO 8601: {value}")
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)  # 시간대 없으면 UTC로 비교


def make_playbacks(
    scenes: list[dict[str, Any]], interval: float, errors: list[str]
) -> list[dict[str, Any]]:
    """구역별 재생 순서. 장면이 2개 미만인 구역은 만들지 않는다."""
    by_zone: dict[str, list[tuple[datetime | None, int, str]]] = {}
    for i, sc in enumerate(scenes):
        key = _captured_key(sc["capturedAt"], sc["sceneId"], errors)
        by_zone.setdefault(sc["zoneId"], []).append((key, i, sc["sceneId"]))
    out: list[dict[str, Any]] = []
    for zone, items in by_zone.items():
        if len(items) < 2:
            continue
        dated = sorted((x for x in items if x[0] is not None), key=lambda x: (x[0], x[1]))
        undated = [x for x in items if x[0] is None]
        out.append(
            {
                "zoneId": zone,
                "intervalSeconds": interval,
                "sceneIds": [x[2] for x in dated + undated],
            }
        )
    return out


def assemble(
    manifest_path: Path,
    rip_path: Path,
    people_path: Path,
    out_dir: Path,
    zone_map: dict[str, str] | None = None,
    all_splits: bool = False,
    interval: float = 3.0,
    playbacks: bool = True,
) -> tuple[dict[str, Any] | None, list[str]]:
    """(번들 dict, []) 또는 (None, 위반 전체). 성공하면 out_dir에 저장한다."""
    errors: list[str] = []
    manifest = _load(manifest_path, Manifest, "manifest", errors)
    rips = _load(rip_path, RipResults, "rip", errors)
    peoples = _load(people_path, PeopleResults, "people", errors)
    if manifest is None or rips is None or peoples is None:
        return None, errors

    all_ids = [f.sceneId for f in manifest.frames]
    for sid in sorted({i for i in all_ids if all_ids.count(i) > 1}):
        errors.append(f"manifest: duplicate sceneId {sid}")
    rip_by = _index(rips.results, set(all_ids), "rip", errors)
    people_by = _index(peoples.results, set(all_ids), "people", errors)

    frames = [f for f in manifest.frames if all_splits or f.split == "DEMO"]
    base = manifest_path.parent.resolve()
    zone_map = zone_map or {}
    scenes: list[dict[str, Any]] = []
    copies: dict[str, Path] = {}

    for f in frames:
        zone = f.zoneId or zone_map.get(f.sceneId)
        if zone not in ZONES:
            errors.append(f"{f.sceneId}: zoneId missing (manifest zoneId or --zone-map)")
        img = (base / f.relativeImagePath).resolve()
        if base not in img.parents:
            errors.append(f"{f.sceneId}: relativeImagePath escapes the manifest folder")
        elif not img.is_file():
            errors.append(f"{f.sceneId}: image not found: {f.relativeImagePath}")
        elif copies.get(img.name, img) != img:
            errors.append(f"{f.sceneId}: image filename collision: {img.name}")
        else:
            copies[img.name] = img

        groups: dict[str, Any] = {}
        for label, by in (("rip", rip_by), ("people", people_by)):
            r = by.get(f.sceneId)
            if r is None:
                groups[label] = {"source": "UNAVAILABLE", "detections": []}
            elif r.cameraId != f.cameraId:
                errors.append(
                    f"{f.sceneId}: {label} cameraId {r.cameraId} != manifest {f.cameraId}"
                )
            else:
                groups[label] = {
                    "source": r.source,
                    "detections": [d.model_dump(exclude_none=False) for d in r.detections],
                }
        if len(groups) < 2 or zone is None:
            continue
        rip_g, people_g = RipGroup(**groups["rip"]), PeopleGroup(**groups["people"])
        real = "MODEL_OUTPUT" in (rip_g.source, people_g.source)
        scenes.append(
            {
                "sceneId": f.sceneId,
                "cameraId": f.cameraId,
                "zoneId": zone,
                "capturedAt": f.capturedAt,
                "mediaPath": img.name,
                "inputMode": "ARCHIVE" if real else "SIMULATED",
                "assessment": compute_assessment(rip_g, people_g),
                "rip": groups["rip"],
                "people": groups["people"],
            }
        )

    if interval <= 0:
        errors.append(f"interval must be > 0, got {interval}")
    pbs = make_playbacks(scenes, interval, errors) if playbacks else []
    if errors:
        return None, errors

    bundle: dict[str, Any] = {"schemaVersion": 1, "scenes": scenes}
    if pbs:
        bundle["playbacks"] = pbs
    # 서버와 같은 검사를 통과해야 저장한다: 임시 폴더에서 검사한 뒤 복사
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        (stage / "assets").mkdir()
        for name, src in copies.items():
            shutil.copy2(src, stage / "assets" / name)
        (stage / "bundle.v1.json").write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        loaded, problems = validate_file(stage / "bundle.v1.json")
        if loaded is None:
            return None, [f"built bundle invalid: {p}" for p in problems]
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, out_dir, dirs_exist_ok=True)
    return bundle, []


def _parse_zone_map(raw: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in (raw or "").split(","):
        if pair.strip():
            key, _, val = pair.partition("=")
            out[key.strip()] = val.strip()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ripeye.build_bundle")
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--rip", required=True, type=Path)
    ap.add_argument("--people", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--zone-map", help="예: S01=A,S02=B (manifest에 zoneId가 없을 때)")
    ap.add_argument("--all-splits", action="store_true", help="DEMO 외 split도 포함")
    ap.add_argument("--interval", type=float, default=3.0, help="재생 표시 간격(초), 기본 3")
    ap.add_argument("--no-playbacks", action="store_true", help="재생 순서를 만들지 않는다")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    bundle, errors = assemble(
        args.manifest,
        args.rip,
        args.people,
        args.out,
        _parse_zone_map(args.zone_map),
        args.all_splits,
        args.interval,
        not args.no_playbacks,
    )
    if bundle is None:
        print(f"FAIL build: {len(errors)} violations")
        for e in errors:
            print(f"  - {e}")
        return 1
    from app.ripeye.check_bundle import main as check

    print(f"BUILT {args.out / 'bundle.v1.json'}: {len(bundle['scenes'])} scenes")
    print(f"PLAYBACKS {len(bundle.get('playbacks', []))} zones")
    return check([str(args.out / "bundle.v1.json")])


if __name__ == "__main__":
    raise SystemExit(main())
