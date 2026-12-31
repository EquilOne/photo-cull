# PhotoCull

A Python CLI that scans photo shoots, builds a metadata manifest, scores RAW/JPEG images, and clusters bursts and brackets. It reports scores, groups, and review reasons without exporting, deleting, or rejecting files.

## What This Does

PhotoCull scans a photo shoot folder recursively, reads EXIF data with exiftool, and builds a manifest. On a full run, it scores RAW/JPEG previews using 3×3 tile sharpness metrics and exposure-tail flags, records perceptual hashes, and clusters images into time bursts, cross-burst near-duplicates, and exposure/focus brackets with review routing. PhotoCull does not delete, export, or automatically reject files.

## Getting Started

Prerequisites:

- **Python 3.13** (only — the project is pinned to it) with [uv](https://docs.astral.sh/uv/)
- **exiftool** — a system binary, not a pip dependency:
  - Arch: `sudo pacman -S perl-image-exiftool`
  - Debian/Ubuntu: `sudo apt install libimage-exiftool-perl`
  - macOS: `brew install exiftool`
  - Verify with `exiftool -ver`

Install and run:

```bash
git clone git@github.com:EquilOne/photo-cull.git
cd PhotoCull
uv sync                              # creates .venv and installs the project
uv run photo-cull <shoot-dir> --dry-run   # prints the photo count and a folder-structure summary
uv run photo-cull <shoot-dir>             # scores and clusters every image, prints the directory and group summaries, and writes logs/photo-cull.log
```

The implemented workflow is ingest, scoring, and burst/bracket clustering. Keeper export, `report.csv`, and config files are not implemented yet.

## Usage

```bash
uv run photo-cull <shoot-dir> [flags]
```

| Flag | Description |
| --- | --- |
| `-n` / `--dry-run` | Print the dry-run report: the total photo count plus a folder-structure summary — one line per directory (tree-indented) with its image count and capture date, `earliest → latest` date range, `(+N undated)` for files missing EXIF dates, or `no dates` when a directory has none — then exit without scoring or clustering |
| `-v` / `--verbose` | Also print the full manifest, one entry per photo (file type, capture time, exposure, ISO, aperture; scored runs add supported-format/score status, `Group ID`, `Group basis`, `Bracket verdict`, and `Review reason`) |
| `-T` / `--threshold` | Minimum score to keep (float, default `0.75`); accepted by the CLI but currently not applied |
| `-x` / `--exiftool` | Path to the exiftool binary, overriding automatic detection |

Exiftool is located in this order: the `--exiftool` flag, the `PHOTO_CULL_EXIFTOOL` environment variable, then `PATH`. If none is found, PhotoCull prints an install hint to stderr and exits with code 1.

## Supported Formats

- **RAW**: `.arw` `.cr2` `.cr3` `.nef` `.orf` `.rw2` `.dng` `.raf` `.srw` `.pef` `.araw`
- **JPEG**: `.jpg` `.jpeg` `.jpe` `.jfif`
- **Other images** (parsed, tagged `other`): png, webp, tif/tiff, bmp, heic/heif, avif, psd, gif, jxl, exr, hdr, tga, svg, ico, xcf

## Status & Roadmap

Implemented:

- [x] Ingest — recursive folder scan and EXIF manifest
- [x] Sharpness / exposure scoring
- [x] Burst and bracket clustering — time-burst grouping, cross-burst pHash linking, exposure & focus bracket detection, and review routing

Planned, in order:

- [ ] Export of a clean keepers folder (`report.csv` + `cull.toml`)
- [ ] Progress bar / ETA polish
- [ ] LLM / decision-model escalation for borderline picks

## How It Works

Each scan shells out to exiftool once as a batch JSON call (`-j -n -config "" -m`), and each result becomes a `ManifestEntry` dataclass. Missing EXIF fields are `None` (not placeholders), capture times are normalized to ISO 8601, and `file_type` is derived from the file extension.

On a scored run, each RAW/JPEG becomes a ≤1024×1024 grayscale preview (RAW files extract their embedded thumbnail via `extract_thumb()` first and fall back to `rawpy.postprocess` with no auto-brightening when unavailable). Scoring computes Laplacian variance and Tenengrad metrics across a 3×3 tile grid (using the median tile Laplacian variance as global `sharpness`), `estimated_ev`, exposure tail fractions, and a 64-bit perceptual hash (`phash`). Near-black or near-white fractions ≥ 0.30 set review flags; either fraction ≥ 0.50 applies an exposure-fit factor of 0.8. The composite score is sharpness × exposure fit. Unsupported formats and decode failures are marked unscored.

Next, `cluster_manifest()` groups and labels entries using pure-stdlib logic (never opening images or importing `numpy`, `PIL`, `rawpy`, or `imagehash`). A `DisjointSet` forms time bursts using a default `1.5 s` window plus dual-anchor long-exposure bridging (preferring `SonyExposureTime2` over rounded nominal `ExposureTime`). Each **original time burst** is classified independently by EXIF-first + behavioral exposure-bracket detection (geometric EV ladder + flat tile sharpness) and focus-bracket detection (constant EV + patchwise unimodal tile sweeps + directed `h / v` motion-blur guard). Cross-burst single-linkage pHash linking (`Hamming ≤ 10`) then connects near-duplicates (including undated frames) without altering bracket verdicts. Every group also computes top-2 `sharpness_margin` (`≤ 10%` adds `sharpness_margin` without clearing a bracket verdict). All triggered review reasons are retained in `review_reasons` (without overwriting scoring `review_flags`), with primary display precedence `near_bracket_2frame → motion_blur → behavior_inconclusive → sharpness_margin`. Accepted v1 trade-offs: single-linkage pHash chaining can merge `A–B–C` even when `dist(A, C) > threshold`; focus-breathing scale drift and LENR 2× dark-frame bridging are deferred post-v1.

Every run — dry-run and scored — also writes a human-readable `logs/photo-cull.log`: a header (timestamp, source directory, CLI args, platform and Python version), a full per-entry report (scoring detail for scored entries, the reason for unscored ones), and a footer with the total photo count and elapsed time. Scored runs also include a `Groups:` summary section (basis, count, bracket verdicts, primary/all review reasons, and sharpness margin) and per-entry clustering and bidirectional pHash-link details; dry runs stay unscored and unclustered. A previous log is rotated to `logs/backups/photo-cull-<mtime>.log` before each run; `logs/` is gitignored.

## Development

Requirements: Python 3.13 only (`.python-version` is pinned) with [uv](https://docs.astral.sh/uv/), plus exiftool (see [Getting Started](#getting-started)). `uv.lock` is committed — use `uv sync`, not plain `pip install`:

```bash
uv sync                      # creates .venv and installs the project + dev group
uv run photo-cull <shoot-dir> --dry-run
```

Testing, linting, and type checking (dev group):

```bash
uv run pytest                # unit tests
uv run ruff check            # lint
uv run ruff format           # format
uv run ty check              # type check
```

Ruff uses `select = ["E", "F", "I", "UP", "B", "SIM"]` with a line length of 88. Runtime dependencies are declared in `[project] dependencies` (`imagehash` for perceptual hashing in scoring, `numpy`, `pillow`, and `rawpy`); dev tooling (`pytest`, `ruff`, `ty`) lives in `[dependency-groups] dev` only.

`tests/` contains 113 unit tests runnable via `uv run pytest`. No CI or pre-commit hooks exist yet.

`ty` is pre-1.0 and pinned (`>=0.0.109`) and ships breaking config changes often. Upgrade it deliberately with `uv lock --upgrade-package ty` — never a blanket `uv lock --upgrade`.

Project layout (`src/photo_cull/`):

| Module | Purpose |
| --- | --- |
| `exiftool.py` | Binary wrapper — the only module that shells out |
| `ingest.py` | Manifest building, `ManifestEntry` dataclass, `format_directory_summary()` folder-tree output |
| `scoring.py` | RAW/JPEG preview decoding and sharpness/exposure scoring (`score_manifest()`, `PreviewDecodeError`) |
| `clustering.py` | Pure-stdlib `DisjointSet`, `cluster_manifest()`, time/pHash grouping, exposure & focus bracket classifiers, review routing, and `GroupSummary`/`ClusterSummary` |
| `log.py` | Run-log rotation, group summary formatting, and per-entry report writer (`rotate_run_log()`, `format_group_summary_lines()`, `write_run_log()`) |
| `cli.py` | Argparse and `main()` |
| `constants.py` | Extension lists and `file_type` derivation, plus `PREVIEW_MAX_SIZE_PX`, `RAW_POSTPROCESS_PARAMS`, `RAW_OUTPUT_BITS_PER_SAMPLE`, and clustering tolerances |

Note for contributors: the console script maps `photo-cull = "photo_cull:main"`, and `__init__.py` re-exports `main` from `.cli` (its `__all__` satisfies ruff F401). Never point the script at `photo_cull.cli:main`.

## License

[Apache License 2.0](LICENSE)
