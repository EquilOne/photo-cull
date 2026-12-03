# PhotoCull

A Python CLI that culls photo shoots — ingest a folder, build a manifest, and (eventually) keep only the keepers.

## What This Does

PhotoCull scans a photo shoot folder recursively, reads each image's EXIF data via exiftool, and builds a photo manifest (path, capture time, exposure, ISO, aperture, file type). It then scores each RAW/JPEG: the image is decoded to a grayscale preview of at most 1024×1024 px, sharpness is measured as the variance of a signed Laplacian over the preview, and exposure is measured as the median luma plus the fractions of near-black and near-white pixels (extreme tails raise review flags and penalize the exposure fit). A composite score (sharpness × exposure fit) ranks the frames. It is the first two stages of a planned pipeline that will cluster and export a clean folder of keeper photos — PhotoCull **does not delete files or auto-reject anything**.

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
uv run photo-cull <shoot-dir>             # scores every image and prints the scored report
```

That's the full working state today: ingest plus scoring — a fresh clone with Python 3.13, uv, and exiftool reaches it without any extra steps.

## Usage

```bash
uv run photo-cull <shoot-dir> [flags]
```

| Flag | Description |
| --- | --- |
| `-n` / `--dry-run` | Print the dry-run report: the total photo count plus a folder-structure summary — one line per directory (tree-indented) with its image count and capture date, `earliest → latest` date range, `(+N undated)` for files missing EXIF dates, or `no dates` when a directory has none — then exit without scoring |
| `-V` / `--verbose` | Also print the full manifest, one entry per photo (file type, capture time, exposure, ISO, aperture; scored runs add scorable/score status) |
| `-T` / `--threshold` | Scoring threshold (float, default `0.75`) — accepted but not yet applied to the scoring stage |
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

Planned, in order:

- [ ] Burst and bracket clustering
- [ ] Export of a clean keepers folder
- [ ] LLM / decision-model escalation for borderline picks

## How It Works

Each scan shells out to exiftool once as a batch JSON call (`-j -n -config "" -m`), and each result becomes a `ManifestEntry` dataclass. Missing EXIF fields are `None` (not placeholders), capture times are normalized to ISO 8601, and `file_type` is derived from the file extension.

On a scored run, each RAW/JPEG is decoded to a ≤1024×1024 grayscale preview (RAW prefers the embedded preview via `rawpy`, falling back to a full postprocess; JPEG goes through Pillow with EXIF orientation applied). Sharpness is the variance of a signed Laplacian over the preview pixels; exposure fit comes from the preview's median luma plus near-black/near-white tail fractions — tail fractions ≥ 0.30 set review flags, ≥ 0.50 cut the exposure fit to 0.8 — and the composite score is sharpness × exposure fit. Unsupported types (e.g. `.psd`) and images that fail to decode are marked unscored with a reason; the batch never stops.

Every run — dry-run and scored — also writes a human-readable `logs/photo-cull.log`: a header (timestamp, source directory, CLI args, platform and Python version), a full per-entry report (scoring detail for scored entries, the reason for unscored ones), and a footer with the total photo count and elapsed time. A previous log is rotated to `logs/backups/photo-cull-<mtime>.log` before each run; `logs/` is gitignored.

## Development

Requirements: Python 3.13 only (`.python-version` is pinned) with [uv](https://docs.astral.sh/uv/), plus exiftool (see [Getting Started](#getting-started)). `uv.lock` is committed — use `uv sync`, not plain `pip install`:

```bash
uv sync                      # creates .venv and installs the project + dev group
uv run photo-cull <shoot-dir> --dry-run
```

Linting and type checking (dev group):

```bash
uv run ruff check            # lint
uv run ruff format           # format
uv run ty check              # type check
```

Ruff uses `select = ["E", "F", "I", "UP", "B", "SIM"]` with a line length of 88. Runtime dependencies are declared in `[project] dependencies` (`numpy`, `pillow`, `rawpy` — used by the scoring stage); dev tooling lives in `[dependency-groups] dev` only.

No tests, CI, or pre-commit exist yet, and pytest is not set up — a contributor wanting to test would need to add it to `pyproject.toml` first.

`ty` is pre-1.0 and pinned (`>=0.0.109`) and ships breaking config changes often. Upgrade it deliberately with `uv lock --upgrade-package ty` — never a blanket `uv lock --upgrade`.

Project layout (`src/photo_cull/`):

| Module | Purpose |
| --- | --- |
| `exiftool.py` | Binary wrapper — the only module that shells out |
| `ingest.py` | Manifest building, `ManifestEntry` dataclass, `directory_summary()` folder-tree output |
| `scoring.py` | RAW/JPEG preview decoding and sharpness/exposure scoring (`score_imgs()`, `PreviewFailure`) |
| `log.py` | Run-log setup and rotation, per-entry report writer |
| `cli.py` | Argparse and `main()` |
| `constants.py` | Extension lists and `file_type` derivation, plus `THUMBNAIL_SIZE`, `RAW_PARAMS`, `OUTPUT_BPS` |

Note for contributors: the console script maps `photo-cull = "photo_cull:main"`, and `__init__.py` re-exports `main` from `.cli` (its `__all__` satisfies ruff F401). Never point the script at `photo_cull.cli:main`.

## License

[Apache License 2.0](LICENSE)
