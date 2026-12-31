from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .constants import JPEG_EXTENSIONS, RAW_EXTENSIONS
from .exiftool import fetch_exif_records


class FileType(StrEnum):
    RAW = "raw"
    JPEG = "jpeg"
    OTHER = "other"


class ReviewFlag(StrEnum):
    NEAR_BLACK = "review_near_black"
    NEAR_WHITE = "review_near_white"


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


class EvSource(StrEnum):
    EXIF = "exif"
    ESTIMATED_EV = "estimated_ev"


@dataclass(frozen=True)
class BracketExif:
    exposure_mode: int | None = None
    has_direct_exposure_bracket: bool = False
    has_partial_exposure_bracket: bool = False
    is_focus_bracket: bool = False
    is_hdr_or_merged: bool = False
    is_wb_bracket: bool = False
    shot_number: int | None = None
    evidence_tags: tuple[str, ...] = ()


@dataclass
class ManifestEntry:
    aperture: float | None
    capture_time: str | None
    exposure_seconds: float | None
    file_type: FileType
    iso: int | None
    path: str
    subsec_seconds: float | None
    bracket_exif: BracketExif | None = None
    bracket_verdict: BracketVerdict | None = None
    composite_score: float | None = None
    estimated_ev: float | None = None
    actual_exposure_seconds: float | None = None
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
    review_reasons: frozenset[ReviewReason] = frozenset()
    score_status: ScoreStatus | None = None
    sharpness: float | None = None
    # Lesson 5: 3×3 grid, row-major.
    tile_laplacian_variances: tuple[float, ...] | None = None
    tile_tenengrad_totals: tuple[float, ...] | None = None
    tile_tenengrad_horiz_strengths: tuple[float, ...] | None = None
    tile_tenengrad_vert_strengths: tuple[float, ...] | None = None
    unscored_reason: str | None = None

    @property
    def is_supported_format(self) -> bool:
        return self.file_type != FileType.OTHER


def _classify_file_type(path: str) -> FileType:
    suffix = Path(path).suffix.lower() if "." in path else ""
    if suffix in RAW_EXTENSIONS:
        return FileType.RAW
    if suffix in JPEG_EXTENSIONS:
        return FileType.JPEG
    return FileType.OTHER


def _first_nonempty(record: dict, *keys: str):
    for key in keys:
        raw_value = record.get(key)
        if raw_value is not None and raw_value != "":
            return raw_value
    return None


def _format_iso_capture_time(raw_datetime: str | None) -> str | None:
    """EXIF dates look like '2024:05:03 10:22:31' -> ISO 8601."""
    if not raw_datetime:
        return None
    date_part, _, time_part = raw_datetime.partition(" ")
    return (
        f"{date_part.replace(':', '-')}T{time_part}"
        if time_part
        else date_part.replace(":", "-")
    )


def _parse_subsec_seconds(raw_subsec: int | str | None) -> float | None:
    """Convert EXIF SubSecTimeOriginal digits (int or zero-padded str) to seconds."""
    if raw_subsec is None:
        return None
    digits = str(raw_subsec).strip()
    if not digits or not digits.isdigit():
        return None
    return int(digits) / (10 ** len(digits))


def _parse_float(
    record: dict, *keys: str, require_positive: bool = False
) -> float | None:
    for key in keys:
        raw_value = record.get(key)
        if raw_value is None or raw_value == "":
            continue
        try:
            parsed_value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(parsed_value):
            continue
        if require_positive and parsed_value <= 0:
            continue
        return parsed_value
    return None


def _parse_int(raw_value: object) -> int | None:
    if raw_value is None or raw_value == "" or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, float):
        return (
            int(raw_value)
            if math.isfinite(raw_value) and raw_value.is_integer()
            else None
        )
    if isinstance(raw_value, str):
        text = raw_value.strip()
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _parse_str(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    return text or None


def _is_active_tag_value(raw_value: object) -> bool:
    """Return True if an exiftool -n tag value represents an active/non-zero state."""
    if raw_value is None or raw_value == "":
        return False
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, (int, float)):
        return math.isfinite(raw_value) and raw_value != 0
    text = str(raw_value).strip().lower()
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


def _extract_bracket_exif(
    record: dict, make: str | None, model: str | None
) -> BracketExif | None:
    brand = f"{make or ''} {model or ''}".lower()
    evidence: list[str] = []

    exposure_mode = _parse_int(_first_nonempty(record, "ExposureMode"))
    has_direct_exposure = False
    has_partial_exposure = False
    is_focus_bracket = False
    is_hdr_or_merged = False
    is_wb_bracket = False

    if exposure_mode == 2:
        has_direct_exposure = True
        evidence.append("ExposureMode=2")

    # Direct mode evidence by brand (Lesson 6 tiers).
    if "canon" in brand:
        bracket_mode = _parse_int(_first_nonempty(record, "BracketMode"))
        if bracket_mode == 1:
            has_direct_exposure = True
            evidence.append("Canon:BracketMode=1")
        if _is_active_tag_value(_first_nonempty(record, "AutoExposureBracketing")):
            has_direct_exposure = True
            evidence.append("Canon:AutoExposureBracketing")
    if "sony" in brand:
        release_mode = _parse_int(_first_nonempty(record, "ReleaseMode"))
        if release_mode == 5:
            has_direct_exposure = True
            evidence.append("Sony:ReleaseMode=5")
    if "panasonic" in brand:
        burst_mode = _parse_int(_first_nonempty(record, "BurstMode"))
        if burst_mode == 2:
            has_direct_exposure = True
            evidence.append("Panasonic:BurstMode=2")
    if "nikon" in brand:
        bracket_set = _first_nonempty(record, "BracketSet")
        bracket_set_code = _parse_int(bracket_set)
        if bracket_set_code in {0, 1} or (
            isinstance(bracket_set, str) and "ae" in bracket_set.lower()
        ):
            has_direct_exposure = True
            evidence.append(f"Nikon:BracketSet={bracket_set}")

    # Partial / supporting exposure-bracket evidence.
    shot_number = _parse_int(
        _first_nonempty(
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
        if _is_active_tag_value(record.get(key)):
            has_partial_exposure = True
            evidence.append(key)

    # Distinct non-exposure / exclusion signals (Lesson 6).
    for key in ("FocusBracketing", "FocusBracketingInfo", "FocusBracket"):
        if _is_active_tag_value(record.get(key)):
            is_focus_bracket = True
            evidence.append(key)

    for key in ("HDR", "HDRInfo", "HDRSetting", "HDRLevel", "MergedImages"):
        if _is_active_tag_value(record.get(key)):
            is_hdr_or_merged = True
            evidence.append(key)

    for key, val in record.items():
        if key.startswith("WBBracket") and _is_active_tag_value(val):
            is_wb_bracket = True
            evidence.append(key)

    if (
        exposure_mode is None
        and not has_direct_exposure
        and not has_partial_exposure
        and not is_focus_bracket
        and not is_hdr_or_merged
        and not is_wb_bracket
        and shot_number is None
    ):
        return None

    return BracketExif(
        exposure_mode=exposure_mode,
        has_direct_exposure_bracket=has_direct_exposure,
        has_partial_exposure_bracket=has_partial_exposure,
        is_focus_bracket=is_focus_bracket,
        is_hdr_or_merged=is_hdr_or_merged,
        is_wb_bracket=is_wb_bracket,
        shot_number=shot_number,
        evidence_tags=tuple(evidence),
    )


def _get_capture_date(entry: ManifestEntry) -> str | None:
    if entry.capture_time is None:
        return None
    return entry.capture_time.partition("T")[0]


def _format_date_span(dates: list[str], undated_count: int) -> str:
    unique = sorted(set(dates))
    if not unique:
        return "no dates"
    span = unique[0] if len(unique) == 1 else f"{unique[0]} → {unique[-1]}"
    return f"{span} (+{undated_count} undated)" if undated_count else span


def _format_tree_prefix(dirs: list[tuple[str, ...]], dir_parts: tuple[str, ...]) -> str:
    prefix = ""
    for depth, part in enumerate(dir_parts):
        siblings = [
            p[depth] for p in dirs if len(p) > depth and p[:depth] == dir_parts[:depth]
        ]
        is_last = part == max(siblings)
        prefix += "└── " if is_last else "├── "
        if depth < len(dir_parts) - 1:
            prefix += "    " if is_last else "│   "
    return prefix


def format_directory_summary(manifest: list[ManifestEntry], src_dir: Path) -> list[str]:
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

    dir_labels = ["." if not parts else "/".join(parts) + "/" for parts in dirs]
    prefixed = [
        _format_tree_prefix(dirs, parts) + dir_label
        for parts, dir_label in zip(dirs, dir_labels, strict=True)
    ]
    name_width = max(len(line) for line in prefixed)
    count_width = max(len(str(len(by_dir[parts]))) for parts in dirs)

    lines = []
    for parts, prefixed_label in zip(dirs, prefixed, strict=True):
        entries = by_dir[parts]
        if not entries:
            lines.append(".")
            continue
        dates = [date for entry in entries if (date := _get_capture_date(entry))]
        undated_count = len(entries) - len(dates)
        count_text = f"{len(entries)} photo{'' if len(entries) == 1 else 's'}"
        lines.append(
            f"{prefixed_label:<{name_width}}  {count_text:>{count_width}}  "
            f"{_format_date_span(dates, undated_count)}"
        )
    return lines


def build_manifest(paths: list[str]) -> list[ManifestEntry]:
    """Build the manifest: one entry per file, missing EXIF fields are None."""
    records = fetch_exif_records(paths)

    entries = []
    for record in records:
        path = record.get("SourceFile", "")
        file_type: FileType = _classify_file_type(path)
        make = _parse_str(_first_nonempty(record, "Make"))
        model = _parse_str(_first_nonempty(record, "Model"))
        entries.append(
            ManifestEntry(
                path=path,
                capture_time=_format_iso_capture_time(
                    _first_nonempty(record, "DateTimeOriginal", "CreateDate")
                ),
                exposure_seconds=_parse_float(
                    record, "ExposureTime", require_positive=True
                ),
                actual_exposure_seconds=_parse_float(
                    record, "SonyExposureTime2", require_positive=True
                ),
                exposure_compensation=_parse_float(
                    record, "ExposureCompensation", "ExposureBiasValue"
                ),
                iso=_parse_int(_first_nonempty(record, "ISO")),
                aperture=_parse_float(
                    record, "FNumber", "ApertureValue", require_positive=True
                ),
                file_type=file_type,
                subsec_seconds=_parse_subsec_seconds(
                    _first_nonempty(record, "SubSecTimeOriginal")
                ),
                make=make,
                model=model,
                bracket_exif=_extract_bracket_exif(record, make, model),
            )
        )
    return entries
