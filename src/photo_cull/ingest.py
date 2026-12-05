from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .constants import JPEG_EXTENSIONS, RAW_EXTENSIONS
from .exiftool import run_exiftool_json


class FileType(StrEnum):
    RAW = "raw"
    JPEG = "jpeg"
    OTHER = "other"


class ReviewFlag(StrEnum):
    RNBLACK = "review_near_black"
    RNWHITE = "review_near_white"


class ReviewReason(StrEnum):
    BEHAVIOR_INCONCLUSIVE = "behavior_inconclusive"
    MOTION_BLUR = "motion_blur"
    SHARPNESS_MARGIN = "sharpness_margin"
    NEAR_BRACKET_2FRAME = "near_bracket_2frame"


class ScoreStatus(StrEnum):
    SCORED = "scored"
    UNSCORED = "unscored"


class GroupBasis(StrEnum):
    TIME = "time"
    PHASH = "phash"


class BracketVerdict(StrEnum):
    EXPOSURE = "exposure"
    FOCUS = "focus"


@dataclass
class ManifestEntry:
    path: str
    capture_time: str | None
    exposure: float | None
    iso: int | None
    aperture: float | None
    file_type: FileType
    bracket_verdict: BracketVerdict | None = None
    composite_score: float | None = None
    ev_est: float | None = None
    exposure_compensation: float | None = None
    exposure_fit: float | None = None
    group_basis: GroupBasis | None = None
    group_id: int | None = None
    phash: str | None = None
    preview_median_luma: float | None = None
    preview_near_black_fraction: float | None = None
    preview_near_white_fraction: float | None = None
    review_flags: frozenset[ReviewFlag] | None = frozenset()
    review_reason: ReviewReason | None = None
    score_status: ScoreStatus | None = None
    sharpness: float | None = None
    subsec: float | None = None
    # Lesson 5: 3×3 grid, row-major.
    tile_laplacian_var: tuple[float, ...] | None = None
    tile_tenengrad_total: tuple[float, ...] | None = None
    tenengrad_horiz_strength: tuple[float, ...] | None = None
    tenengrad_vert_strength: tuple[float, ...] | None = None
    unscorable_reason: str | None = None

    @property
    def is_scorable(self) -> bool:
        return self.file_type != "other"


def _file_type(path: str) -> FileType:
    suffix = Path(path).suffix.lower() if "." in path else ""
    ext = f"{suffix}"
    if ext in RAW_EXTENSIONS:
        return FileType.RAW
    if ext in JPEG_EXTENSIONS:
        return FileType.JPEG
    return FileType.OTHER


def _first(record: dict, *keys: str):
    for key in keys:
        value = record.get(key)
        if value is not None and value != "":
            return value
    return None


def _iso_capture_time(value: str | None) -> str | None:
    """EXIF dates look like '2024:05:03 10:22:31' -> ISO 8601."""
    if not value:
        return None
    date_part, _, time_part = value.partition(" ")
    return (
        f"{date_part.replace(':', '-')}T{time_part}"
        if time_part
        else date_part.replace(":", "-")
    )


def _aperture_value(record: dict, *keys: str) -> float | None:
    for key in keys:
        value = record.get(key)
        if value is None or value == "":
            continue
        try:
            value_f: float = float(value)
        except (TypeError, ValueError):
            continue
        if value_f == 0:
            continue
        return value_f
    return None


def _capture_date(entry: ManifestEntry) -> str | None:
    if entry.capture_time is None:
        return None
    return entry.capture_time.partition("T")[0]


def _date_span(dates: list[str], undated: int) -> str:
    unique = sorted(set(dates))
    if not unique:
        return "no dates"
    span = unique[0] if len(unique) == 1 else f"{unique[0]} → {unique[-1]}"
    return f"{span} (+{undated} undated)" if undated else span


def _tree_prefix(dirs: list[tuple[str, ...]], parts: tuple[str, ...]) -> str:
    prefix = ""
    for depth, part in enumerate(parts):
        siblings = [
            p[depth] for p in dirs if len(p) > depth and p[:depth] == parts[:depth]
        ]
        last = part == max(siblings)
        prefix += "└── " if last else "├── "
        if depth < len(parts) - 1:
            prefix += "    " if last else "│   "
    return prefix


def directory_summary(manifest: list[ManifestEntry], src_dir: Path) -> list[str]:
    """Folder-structure view: one line per directory with images.

    Shows the image count and the capture date (or date range) of that
    directory's files, relative to src_dir. Directories without images
    are skipped.
    """
    by_dir: dict[tuple[str, ...], list[ManifestEntry]] = {}
    for entry in manifest:
        rel = Path(entry.path).relative_to(src_dir)
        by_dir.setdefault(rel.parts[:-1], []).append(entry)
    by_dir.setdefault((), [])

    dirs = sorted(by_dir)
    if not dirs or not manifest:
        return []

    labels = ["." if not parts else "/".join(parts) + "/" for parts in dirs]
    prefixed = [
        _tree_prefix(dirs, parts) + label
        for parts, label in zip(dirs, labels, strict=True)
    ]
    name_width = max(len(line) for line in prefixed)
    count_width = max(len(str(len(by_dir[parts]))) for parts in dirs)

    lines = []
    for parts, label in zip(dirs, prefixed, strict=True):
        entries = by_dir[parts]
        if not entries:
            lines.append(".")
            continue
        dates = [date for entry in entries if (date := _capture_date(entry))]
        undated = len(entries) - len(dates)
        count = f"{len(entries)} photo{'' if len(entries) == 1 else 's'}"
        lines.append(
            f"{label:<{name_width}}  {count:>{count_width}}  "
            f"{_date_span(dates, undated)}"
        )
    return lines


def build_manifest(paths: list[str]) -> list[ManifestEntry]:
    """Build the manifest: one entry per file, missing EXIF fields are None."""
    records = run_exiftool_json(paths)

    entries = []
    for record in records:
        path = record.get("SourceFile", "")
        file_type: FileType = _file_type(path)
        entries.append(
            ManifestEntry(
                path=path,
                capture_time=_iso_capture_time(
                    _first(record, "DateTimeOriginal", "CreateDate")
                ),
                exposure=_first(record, "ExposureTime"),
                iso=_first(record, "ISO"),
                aperture=_aperture_value(record, "FNumber", "ApertureValue"),
                file_type=file_type,
            )
        )
    return entries
