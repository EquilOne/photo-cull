from __future__ import annotations

import argparse
import os
import platform
import shutil
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .ingest import ManifestEntry, ReviewFlag, ScoreStatus, directory_summary


def prepare_run_log() -> Path:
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
    lines.extend(directory_summary(manifest, src_dir))

    for item in manifest:
        block = (
            f"Name: {Path(item.path).name}\n"
            f"File type: {item.file_type}\n"
            f"Capture time: {item.capture_time}\n"
            f"Exposure: {item.exposure}\n"
            f"ISO: {item.iso}\n"
            f"Aperture: {item.aperture}\n"
            f"Scorable: {item.is_scorable}\n"
            f"Score status: {item.score_status}"
        )
        if item.score_status is ScoreStatus.SCORED:
            block += (
                f"\nSharpness: {item.sharpness}\n"
                f"Exposure fit: {item.exposure_fit}\n"
                f"Preview median luma: {item.preview_median_luma}\n"
                f"Preview near black fraction: {item.preview_near_black_fraction}\n"
                f"Preview near white fraction: {item.preview_near_white_fraction}\n"
                f"Review flags: {_format_review_flags(item.review_flags)}\n"
                f"Composite score: {item.composite_score}\n"
            )
        elif item.score_status is ScoreStatus.UNSCORED:
            block += f"\nUnscorable reason: {item.unscorable_reason}\n"
        else:
            block += "\n"
        lines.append(block)

    return lines


def emit_report(
    lines: list[str], log_file: TextIO, *, also_stdout: bool = False
) -> None:
    """Write report lines to the run log (and optionally stdout)."""
    for line in lines:
        if also_stdout:
            print(line)
        log_file.write(line + "\n")


def write_run_log(
    manifest: list[ManifestEntry],
    src_dir: Path,
    args: argparse.Namespace,
    *,
    scored: bool = False,
    elapsed: float = 0.0,
) -> Path:
    log_path = prepare_run_log()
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
        emit_report(report, log_file)
        log_file.write(f"Total photos: {len(manifest)}\nElapsed: {elapsed:.2f} s\n")
    return log_path
