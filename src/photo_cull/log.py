from __future__ import annotations

import argparse
import os
import platform
import shutil
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .ingest import (
    ManifestEntry,
    ReviewFlag,
    ScoreStatus,
    format_directory_summary,
)


def rotate_run_log() -> Path:
    """Ensure logs/ and logs/backups/ exist; rotate any previous run log."""
    log_dir = Path("logs")
    backup_dir = log_dir / "backups"
    log_dir.mkdir(exist_ok=True)
    backup_dir.mkdir(exist_ok=True)

    log_path = log_dir / "photo-cull.log"
    if log_path.exists():
        stamp = datetime.fromtimestamp(log_path.stat().st_mtime).strftime(
            "%Y-%m-%dT%H-%M-%S"
        )
        backup = backup_dir / f"photo-cull-{stamp}.log"
        counter = 0
        while backup.exists():
            counter += 1
            backup = backup_dir / f"photo-cull-{stamp}-{counter}.log"
        shutil.move(log_path, backup)

    return log_path


def _format_review_flags(flags: frozenset[ReviewFlag] | None) -> str:
    if not flags:
        return "none"
    return ", ".join(sorted(flags))


def build_manifest_report(
    manifest: list[ManifestEntry], src_dir: Path, scored: bool = False
) -> list[str]:
    if scored:
        lines = [f"Scored run manifest contains {len(manifest)} photos"]
    else:
        lines = [f"Dry run manifest contains {len(manifest)} photos"]
    lines.extend(format_directory_summary(manifest, src_dir))

    for entry in manifest:
        block = (
            f"Name: {Path(entry.path).name}\n"
            f"File type: {entry.file_type}\n"
            f"Capture time: {entry.capture_time}\n"
            f"Exposure: {entry.exposure_seconds}\n"
            f"ISO: {entry.iso}\n"
            f"Aperture: {entry.aperture}\n"
            f"Supported format: {entry.is_supported_format}\n"
            f"Score status: {entry.score_status}"
        )
        if entry.score_status is ScoreStatus.SCORED:
            block += (
                f"\nSharpness: {entry.sharpness}\n"
                f"Exposure fit: {entry.exposure_fit}\n"
                f"Preview median luma: {entry.preview_median_luma}\n"
                f"Preview near black fraction: {entry.preview_near_black_fraction}\n"
                f"Preview near white fraction: {entry.preview_near_white_fraction}\n"
                f"Review flags: {_format_review_flags(entry.review_flags)}\n"
                f"Composite score: {entry.composite_score}\n"
            )
        elif entry.score_status is ScoreStatus.UNSCORED:
            block += f"\nUnscored reason: {entry.unscored_reason}\n"
        else:
            block += "\n"
        lines.append(block)

    return lines


def write_report_lines(
    lines: list[str], log_file: TextIO, *, echo_stdout: bool = False
) -> None:
    """Write report lines to the run log (and optionally stdout)."""
    for line in lines:
        if echo_stdout:
            print(line)
        log_file.write(line + "\n")


def write_run_log(
    manifest: list[ManifestEntry],
    src_dir: Path,
    args: argparse.Namespace,
    *,
    scored: bool = False,
    elapsed_seconds: float = 0.0,
) -> Path:
    log_path = rotate_run_log()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with log_path.open("w", encoding="utf-8") as log_file:
        log_file.write(
            f"Run started: {now}\n"
            f"Source directory: {src_dir}\n"
            f"CLI args: {vars(args)}\n"
            f"Platform: {platform.platform()} ({platform.machine()}, "
            f"cpus={os.cpu_count()})\n"
            f"Python: {platform.python_version()}\n\n"
        )
        report = build_manifest_report(manifest, src_dir, scored=scored)
        write_report_lines(report, log_file)
        log_file.write(
            f"Total photos: {len(manifest)}\nElapsed: {elapsed_seconds:.2f} s\n"
        )
    return log_path
