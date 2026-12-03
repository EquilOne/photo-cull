import argparse
import os
import sys
import time
from pathlib import Path

from .constants import IMG_FILE_TYPES
from .exiftool import ExiftoolNotFound
from .ingest import ManifestEntry, ScoreStatus, build_manifest, directory_summary
from .log import write_run_log
from .scoring import score_imgs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo-cull",
        description="A cli photo culling app with llm and decision model escalation.",
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="Preview output")
    parser.add_argument("src_path", help="Directory containing source images")
    parser.add_argument(
        "-T", "--threshold", type=float, default=0.75, help="Minimum score to keep"
    )
    parser.add_argument(
        "-x",
        "--exiftool",
        help="Path to the exiftool binary (overrides $PHOTO_CULL_EXIFTOOL)",
    )
    parser.add_argument(
        "-V", "--verbose", help="Prints the full manifest.", action="store_true"
    )
    return parser


def find_image_paths(src_path) -> list[str]:
    image_paths: list[str] = []
    for path, _dirs, files in Path.walk(Path.absolute(src_path)):
        for file in files:
            r_path = (path / file).resolve()
            if not r_path.exists() or not r_path.is_relative_to(
                Path.absolute(src_path).resolve()
            ):
                continue
            if r_path.suffix.lower() in IMG_FILE_TYPES:
                image_paths.append(str(r_path))

    return list(dict.fromkeys(image_paths))


def print_manifest_report(
    manifest: list[ManifestEntry], src_dir, verbose=False, scored=False
):
    if scored:
        print(f"Scored run manifest contains {len(manifest)} photos")
    else:
        print(f"Dry run manifest contains {len(manifest)} photos")
    for line in directory_summary(manifest, src_dir):
        print(line)

    if verbose:
        for item in manifest:
            block = (
                f"Name: {Path(item.path).name}\n"
                f"File type: {item.file_type}\n"
                f"Capture time: {item.capture_time}\n"
                f"Exposure: {item.exposure}\n"
                f"ISO: {item.iso}\n"
                f"Aperture: {item.aperture}"
            )
            if (
                item.score_status is ScoreStatus.SCORED
                and item.composite_score is not None
            ):
                block += f"\nScorable: {item.is_scorable}\n"
                block += f"Score: {round(item.composite_score, 1)}\n"
            elif item.score_status is ScoreStatus.UNSCORED:
                block += f"\nImage was not scored: {item.unscorable_reason}\n"
            else:
                block += f"\nScorable: {item.is_scorable}\n"
            print(block)


def main():
    start_time = time.perf_counter()
    args: argparse.Namespace = build_parser().parse_args()
    if args.exiftool:
        os.environ["PHOTO_CULL_EXIFTOOL"] = args.exiftool

    src_dir = Path(args.src_path).expanduser().absolute()
    candidates: list[str] = find_image_paths(src_dir)

    try:
        manifest = build_manifest(candidates)
    except ExiftoolNotFound as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        print_manifest_report(manifest, src_dir, args.verbose)
        write_run_log(
            manifest,
            src_dir,
            args,
            scored=False,
            elapsed=time.perf_counter() - start_time,
        )
        sys.exit(0)

    scored_manifest = score_imgs(manifest)
    print_manifest_report(scored_manifest, src_dir, args.verbose, scored=True)
    write_run_log(
        scored_manifest,
        src_dir,
        args,
        scored=True,
        elapsed=time.perf_counter() - start_time,
    )
