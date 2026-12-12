import argparse
from collections.abc import Iterator
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.ripeye.build_bundle import Manifest

from .model import InferenceResult
from .people_results import PeopleResultsError, SceneInference, build_people_results


class InferenceIndexEntry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    sceneId: str = Field(min_length=1)
    cameraId: str = Field(min_length=1)
    resultPath: str | None = Field(min_length=1)


class InferenceIndex(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    schemaVersion: Literal[1]
    results: tuple[InferenceIndexEntry, ...]


_RESULT_ADAPTER: Final = TypeAdapter(InferenceResult)


def _read_inferences(index: InferenceIndex, folder: Path) -> Iterator[SceneInference]:
    for entry in index.results:
        if entry.resultPath is None:
            yield SceneInference(entry.sceneId, entry.cameraId, None)
            continue
        relative_path = Path(entry.resultPath)
        path = (folder / relative_path).resolve()
        if relative_path.is_absolute() or not path.is_relative_to(folder):
            raise PeopleResultsError(
                entry.sceneId, "resultPath must be relative to the index folder"
            )
        try:
            result = _RESULT_ADAPTER.validate_json(path.read_bytes(), strict=True)
        except (OSError, ValidationError) as error:
            raise PeopleResultsError(
                entry.sceneId, f"cannot read {entry.resultPath}: {error}"
            ) from error
        yield SceneInference(entry.sceneId, entry.cameraId, result)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Export CCTV inference records as backend people-results.v1.json",
        epilog=(
            'Index rows: {"sceneId":"S01","cameraId":"CAM1","resultPath":"S01.json"}. '
            "Paths are relative to the index. Use null when the scene could not be analyzed."
        ),
    )
    parser.add_argument("--manifest", required=True, type=Path, help="replay manifest.v1.json")
    parser.add_argument(
        "--index", required=True, type=Path, help="v1 JSON index of inference records"
    )
    parser.add_argument(
        "--out", required=True, type=Path, help="output people-results.v1.json path"
    )
    args = parser.parse_args(argv)

    try:
        manifest = Manifest.model_validate_json(args.manifest.read_bytes())
        index = InferenceIndex.model_validate_json(args.index.read_bytes())
        result = build_people_results(
            manifest, _read_inferences(index, args.index.parent.resolve())
        )
        args.out.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    except (OSError, ValidationError, PeopleResultsError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
