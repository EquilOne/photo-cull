import argparse
import os
import sys
import time
from pathlib import Path

from .clustering import ClusterSummary, cluster_manifest
from .constants import IMAGE_EXTENSIONS
from .exiftool import ExiftoolNotFoundError
from .ingest import (
    ManifestEntry,
    ScoreStatus,
    build_manifest,
    format_directory_summary,
)
from .log import format_group_summary_lines, write_run_log
from .scoring import score_manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo-cull",
        description="A cli photo culling app with llm and decision model escalation.",
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="Preview output")
    parser.add_argument("src_dir", help="Directory containing source images")
    parser.add_argument(
        "-T", "--threshold", type=float, default=0.75, help="Minimum score to keep"
    )
    parser.add_argument(
        "-x",
        "--exiftool",
        help="Path to the exiftool binary (overrides $PHOTO_CULL_EXIFTOOL)",
    )
    parser.add_argument(
        "-v", "--verbose", help="Prints the full manifest.", action="store_true"
    )
    return parser


def find_image_paths(src_dir: Path) -> list[str]:
    image_paths: list[str] = []
    resolved_root = Path.absolute(src_dir).resolve()
    for current_dir, _subdirs, filenames in Path.walk(Path.absolute(src_dir)):
        for filename in filenames:
            resolved_path = (current_dir / filename).resolve()
            if not resolved_path.exists() or not resolved_path.is_relative_to(
                resolved_root
            ):
                continue
            if resolved_path.suffix.lower() in IMAGE_EXTENSIONS:
                image_paths.append(str(resolved_path))

    return list(dict.fromkeys(image_paths))


def print_manifest_report(
    manifest: list[ManifestEntry],
    src_dir: Path,
    verbose: bool = False,
    scored: bool = False,
    cluster_summary: ClusterSummary | None = None,
) -> None:
    if scored:
        print(f"Scored run manifest contains {len(manifest)} photos")
    else:
        print(f"Dry run manifest contains {len(manifest)} photos")
    for line in format_directory_summary(manifest, src_dir):
        print(line)

    if cluster_summary is not None and cluster_summary.groups:
        print()
        for line in format_group_summary_lines(cluster_summary):
            print(line)

    if verbose:
        for entry in manifest:
            block = (
                f"Name: {Path(entry.path).name}\n"
                f"File type: {entry.file_type}\n"
                f"Capture time: {entry.capture_time}\n"
                f"Exposure: {entry.exposure_seconds}\n"
                f"ISO: {entry.iso}\n"
                f"Aperture: {entry.aperture}"
            )
            if (
                entry.score_status is ScoreStatus.SCORED
                and entry.composite_score is not None
            ):
                block += f"\nSupported format: {entry.is_supported_format}\n"
                block += f"Score: {round(entry.composite_score, 1)}"
            elif entry.score_status is ScoreStatus.UNSCORED:
                block += f"\nImage was not scored: {entry.unscored_reason}"
            else:
                block += f"\nSupported format: {entry.is_supported_format}"
            if cluster_summary is not None:
                block += (
                    f"\nGroup ID: {entry.group_id}\n"
                    f"Group basis: {entry.group_basis or 'singleton'}\n"
                    f"Bracket verdict: {entry.bracket_verdict or 'none'}\n"
                    f"Review reason: {entry.review_reason or 'none'}"
                )
            block += "\n"
            print(block)


def main() -> None:
    start_time = time.perf_counter()
    args: argparse.Namespace = build_parser().parse_args()
    if args.exiftool:
        os.environ["PHOTO_CULL_EXIFTOOL"] = args.exiftool

    src_dir = Path(args.src_dir).expanduser().absolute()
    candidates: list[str] = find_image_paths(src_dir)

    try:
        manifest = build_manifest(candidates)
    except ExiftoolNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        print_manifest_report(manifest, src_dir, args.verbose)
        write_run_log(
            manifest,
            src_dir,
            args,
            scored=False,
            elapsed_seconds=time.perf_counter() - start_time,
        )
        sys.exit(0)

    score_manifest(manifest)
    cluster_summary = cluster_manifest(manifest)
    print_manifest_report(
        manifest, src_dir, args.verbose, scored=True, cluster_summary=cluster_summary
    )
    write_run_log(
        manifest,
        src_dir,
        args,
        scored=True,
        elapsed_seconds=time.perf_counter() - start_time,
        cluster_summary=cluster_summary,
    )
