# AGENTS.md — PhotoCull

Python CLI `photo-cull` — photo culling with LLM and decision-model escalation. Ingest (P-1461) and scoring (P-1462) stages are implemented; next is Build 3 clustering (P-1463). `README.md` documents usage — keep it in sync, don't duplicate its content here.

## Toolchain & Commands

- uv-managed, backend `uv_build`, **Python 3.13 only** (`.python-version` pinned; `requires-python = ">=3.13"`). Src layout: `src/photo_cull/`. `uv.lock` committed; `.venv/`, `__pycache__/`, `.ruff_cache/` gitignored.
- Dev tooling (in `[dependency-groups] dev`): ruff 0.17.6 (select E, F, I, UP, B, SIM; line-length 88), ty 0.0.109. Runtime dependencies (`[project] dependencies`) now exist: numpy>=2.5.5, pillow>=13.0.0, rawpy>=0.28.0 for the scoring stage. No CI, no pre-commit.

```bash
uv sync                  # create .venv (gitignored), install project
uv run photo-cull        # run the CLI
uv run ruff check [--fix] / uv run ruff format
uv run ty check
```

- **pytest does NOT exist** — no tests, no test config, no `tests/` dir. Do not run or invent pytest; set it up in `pyproject.toml` first if asked to test.
- **`test_shoots/` is a local fixture dir, gitignored** (real JPG/RAW/XMP test files, plus `scoring/` synthetic fixtures and manual focus-pick folders). Use it for manual runs: `uv run photo-cull test_shoots -n` — never commit or reference it as if tracked.
- **ty is pre-1.0 and pinned** (`>=0.0.109`), ships breaking config changes often. Upgrade deliberately: `uv lock --upgrade-package ty`, never blanket `uv lock --upgrade`.

## Conventions

- **Entrypoint gotcha:** console script maps `photo-cull = "photo_cull:main"` — `main` must be importable from the package root. `__init__.py` does `from .cli import main` + `__all__ = ["main"]` (the `__all__` satisfies ruff F401 — don't remove it). Never point the script at `photo_cull.cli:main`.
- **exiftool is a system binary prerequisite, not a pip dependency.** Resolution order in `src/photo_cull/exiftool.py::find_exiftool()`: `$PHOTO_CULL_EXIFTOOL` env (set via CLI flag `-x/--exiftool`) → `shutil.which("exiftool")` → raises `ExiftoolNotFound` with install hints (CLI exits 1, message on stderr). Route all exiftool calls through this one module. (`exiftool.py` keeps a dormant `_bundled_candidate()` lookup for a future PyInstaller build — ignore it until one exists.)
- **exiftool invocation:** batch JSON with `-j -n -config "" -m -charset filename=utf8`. `-config ""` ignores the user's `~/.ExifTool_config` (output stability); `-n` gives numeric values; `-m` keeps one bad file from aborting the batch. **Do NOT add `-f`**: missing EXIF fields must yield `None` in manifest entries (acceptance requirement), not `-`.
- Structure: `exiftool.py` (binary wrapper — only module that shells out), `ingest.py` (manifest building, `ManifestEntry` dataclass, `directory_summary()` folder-tree output), `scoring.py` (RAW/JPEG preview + sharpness/exposure scoring; `score_imgs()`, `PreviewFailure`), `log.py` (run-log setup, rotation, per-entry report writer), `cli.py` (argparse + `main()`), `constants.py` (extension lists; `RAW_EXTENSIONS`/`JPEG_EXTENSIONS` derive `file_type` = raw|jpeg|other; also `THUMBNAIL_SIZE = (1024, 1024)`, `RAW_PARAMS`, `OUTPUT_BPS`).
- **Run log:** route all run-log writes through `log.py` (`write_run_log`). Every successful run — dry-run and scored — writes `logs/photo-cull.log` (header with timestamp/args/platform/Python, full per-entry scoring detail regardless of verbosity, footer with totals and elapsed time); any existing log is rotated to `logs/backups/photo-cull-<mtime>.log` first. `logs/` is gitignored. A failed exiftool run exits before any log is written.
- **CLI output:** `-n/--dry-run` prints the dry-run report and exits (manifest still built; log still written); a default run scores the manifest then prints the scored report; `-V/--verbose` prints the full manifest on stdout. Scoring thresholds (review flags at tail fraction ≥ 0.30, 0.8 `exposure_fit` penalty at ≥ 0.50) are currently inline literals in `scoring.py` — moving them to `constants.py` is an open cleanup item.

## Work Tracking

Development is tracked in Linear — Personal team, project "AI Photo Culling Pipeline". Build 1 (P-1461, ingest) is done. Build 2 (P-1462, scoring) is implemented and DoD-verified on the local `test_shoots/` fixture set. Current step is Build 3 (P-1463, burst/bracket clustering), then Build 4 export (P-1464). Check Linear for the current step rather than guessing scope.
