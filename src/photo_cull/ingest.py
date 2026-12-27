from __future__ import annotations

import math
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


@dataclass(frozen=True)
class BracketExif:
    exposure_mode: int | None = None
    direct_exposure_bracket: bool = False
    partial_exposure_bracket: bool = False
    focus_bracket: bool = False
    hdr_or_merged: bool = False
    wb_bracket: bool = False
    shot_number: int | None = None
    evidence_tags: tuple[str, ...] = ()


@dataclass
class ManifestEntry:
    aperture: float | None
    capture_time: str | None
    exposure: float | None
    file_type: FileType
    iso: int | None
    path: str
    subsec: float | None
    bracket_exif: BracketExif | None = None
    bracket_verdict: BracketVerdict | None = None
    composite_score: float | None = None
    ev_est: float | None = None
    exposure_actual: float | None = None
    exposure_compensation: float | None = None
    exposure_fit: float | None = None
    group_basis: GroupBasis | None = None
    group_id: int | None = None
    make: str | None = None
    model: str | None = None
    phash: str | None = None
    preview_median_luma: float | None = None
    preview_near_black_fraction: float | None = None
    preview_near_white_fraction: float | None = None
    review_flags: frozenset[ReviewFlag] | None = frozenset()
    review_reason: ReviewReason | None = None
    score_status: ScoreStatus | None = None
    sharpness: float | None = None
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


def _subsec_value(value: int | str | None) -> float | None:
    """Convert EXIF SubSecTimeOriginal digits (int or zero-padded str) to seconds."""
    if value is None:
        return None
    digits = str(value).strip()
    if not digits or not digits.isdigit():
        return None
    return int(digits) / (10 ** len(digits))


def _aperture_value(record: dict, *keys: str) -> float | None:
    for key in keys:
        value = record.get(key)
        if value is None or value == "":
            continue
        try:
            value_f: float = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value_f) or value_f <= 0:
            continue
        return value_f
    return None


def _float_value(record: dict, *keys: str, positive_only: bool = False) -> float | None:
    for key in keys:
        value = record.get(key)
        if value is None or value == "":
            continue
        try:
            value_f = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value_f):
            continue
        if positive_only and value_f <= 0:
            continue
        return value_f
    return None


def _int_value(value: object) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _str_value(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _is_nonzero_tag(value: object) -> bool:
    """Return True if an exiftool -n tag value represents an active/non-zero state."""
    if value is None or value == "":
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value != 0
    text = str(value).strip().lower()
    if not text or text in {"0", "off", "none", "n/a", "false", "no", "disabled"}:
        return False
    # Handle multi-value numeric strings like Sony HDR "0 0".
    tokens = text.split()
    all_numeric = True
    any_nonzero = False
    for token in tokens:
        try:
            num = float(token)
        except ValueError:
            all_numeric = False
            break
        if math.isfinite(num) and num != 0:
            any_nonzero = True
    if all_numeric:
        return any_nonzero
    return True


def _bracket_exif(
    record: dict, make: str | None, model: str | None
) -> BracketExif | None:
    brand = f"{make or ''} {model or ''}".lower()
    evidence: list[str] = []

    exposure_mode = _int_value(_first(record, "ExposureMode"))
    direct_exposure = False
    partial_exposure = False
    focus_bracket = False
    hdr_or_merged = False
    wb_bracket = False

    if exposure_mode == 2:
        direct_exposure = True
        evidence.append("ExposureMode=2")

    # Direct mode evidence by brand (Lesson 6 tiers).
    if "canon" in brand:
        bracket_mode = _int_value(_first(record, "BracketMode"))
        if bracket_mode == 1:
            direct_exposure = True
            evidence.append("Canon:BracketMode=1")
        if _is_nonzero_tag(_first(record, "AutoExposureBracketing")):
            direct_exposure = True
            evidence.append("Canon:AutoExposureBracketing")
    if "sony" in brand:
        release_mode = _int_value(_first(record, "ReleaseMode"))
        if release_mode == 5:
            direct_exposure = True
            evidence.append("Sony:ReleaseMode=5")
    if "panasonic" in brand:
        burst_mode = _int_value(_first(record, "BurstMode"))
        if burst_mode == 2:
            direct_exposure = True
            evidence.append("Panasonic:BurstMode=2")
    if "nikon" in brand:
        bracket_set = _first(record, "BracketSet")
        bracket_set_int = _int_value(bracket_set)
        if bracket_set_int in {0, 1} or (
            isinstance(bracket_set, str) and "ae" in bracket_set.lower()
        ):
            direct_exposure = True
            evidence.append(f"Nikon:BracketSet={bracket_set}")

    # Partial / supporting exposure-bracket evidence.
    shot_number = _int_value(
        _first(
            record,
            "BracketShotNumber",
            "ExposureBracketShotNumber",
            "BracketShotNumber2",
        )
    )
    if shot_number is not None and shot_number <= 0:
        shot_number = None

    partial_keys = (
        "BracketShotNumber",
        "ExposureBracketShotNumber",
        "BracketShotNumber2",
        "BracketValue",
        "ExposureBracketValue",
        "ExposureBracketStepSize",
        "AutoBracketing",
        "BracketSettings",
        "BracketingInfo",
        "AEBracketingSteps",
        "BracketProgram",
        "BracketIncrement",
    )
    for key in partial_keys:
        if _is_nonzero_tag(record.get(key)):
            partial_exposure = True
            evidence.append(key)

    # Distinct non-exposure / exclusion signals (Lesson 6).
    for key in ("FocusBracketing", "FocusBracketingInfo", "FocusBracket"):
        if _is_nonzero_tag(record.get(key)):
            focus_bracket = True
            evidence.append(key)

    for key in ("HDR", "HDRInfo", "HDRSetting", "HDRLevel", "MergedImages"):
        if _is_nonzero_tag(record.get(key)):
            hdr_or_merged = True
            evidence.append(key)

    for key, val in record.items():
        if key.startswith("WBBracket") and _is_nonzero_tag(val):
            wb_bracket = True
            evidence.append(key)

    if (
        exposure_mode is None
        and not direct_exposure
        and not partial_exposure
        and not focus_bracket
        and not hdr_or_merged
        and not wb_bracket
        and shot_number is None
    ):
        return None

    return BracketExif(
        exposure_mode=exposure_mode,
        direct_exposure_bracket=direct_exposure,
        partial_exposure_bracket=partial_exposure,
        focus_bracket=focus_bracket,
        hdr_or_merged=hdr_or_merged,
        wb_bracket=wb_bracket,
        shot_number=shot_number,
        evidence_tags=tuple(evidence),
    )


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
        make = _str_value(_first(record, "Make"))
        model = _str_value(_first(record, "Model"))
        entries.append(
            ManifestEntry(
                path=path,
                capture_time=_iso_capture_time(
                    _first(record, "DateTimeOriginal", "CreateDate")
                ),
                exposure=_float_value(record, "ExposureTime", positive_only=True),
                exposure_actual=_float_value(
                    record, "SonyExposureTime2", positive_only=True
                ),
                exposure_compensation=_float_value(
                    record, "ExposureCompensation", "ExposureBiasValue"
                ),
                iso=_int_value(_first(record, "ISO")),
                aperture=_aperture_value(record, "FNumber", "ApertureValue"),
                file_type=file_type,
                subsec=_subsec_value(_first(record, "SubSecTimeOriginal")),
                make=make,
                model=model,
                bracket_exif=_bracket_exif(record, make, model),
            )
        )
    return entries
