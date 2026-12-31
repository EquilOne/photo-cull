# AGENTS.md — PhotoCull

Python CLI `photo-cull` for ingest, image scoring, and burst/bracket clustering. Keeper export, config files, and LLM escalation are not implemented. `README.md` documents usage — keep it in sync, don't duplicate its content here.

## Toolchain & Commands

- uv-managed, backend `uv_build`, **Python 3.13 only** (`.python-version` pinned; `requires-python = ">=3.13"`). Src layout: `src/photo_cull/`. `uv.lock` committed; `.venv/`, `__pycache__/`, `.ruff_cache/`, `.pytest_cache/` gitignored.
- Dev tooling (in `[dependency-groups] dev`): pytest >=9.2.0, ruff >=0.17.6 (select E, F, I, UP, B, SIM; line-length 88), ty >=0.0.109. Runtime dependencies include imagehash, numpy, pillow, and rawpy. No CI or pre-commit.

```bash
uv sync                  # create .venv (gitignored), install project
uv run photo-cull        # run the CLI
uv run pytest            # run unit tests
uv run ruff check [--fix] / uv run ruff format
uv run ty check
```

- **`tests/` holds synthetic `pytest` unit tests** (`uv run pytest`).
- **`test_shoots/` is a local fixture dir, gitignored** (real JPG/RAW/XMP test files, plus `scoring/` synthetic fixtures and manual focus-pick folders). Use it for manual runs: `uv run photo-cull test_shoots -n` — never commit or reference it as if tracked.
- **ty is pre-1.0 and pinned** (`>=0.0.109`), ships breaking config changes often. Upgrade deliberately: `uv lock --upgrade-package ty`, never blanket `uv lock --upgrade`.

## Conventions

- **Entrypoint gotcha:** console script maps `photo-cull = "photo_cull:main"` — `main` must be importable from the package root. `__init__.py` does `from .cli import main` + `__all__ = ["main"]` (the `__all__` satisfies ruff F401 — don't remove it). Never point the script at `photo_cull.cli:main`.
- **exiftool is a system binary prerequisite, not a pip dependency.** Resolution order in `src/photo_cull/exiftool.py::resolve_exiftool()`: `$PHOTO_CULL_EXIFTOOL` env (set via CLI flag `-x/--exiftool`) → `shutil.which("exiftool")` → raises `ExiftoolNotFoundError` with install hints (CLI exits 1, message on stderr). Route all exiftool calls through this one module. (`exiftool.py` keeps a dormant `_find_bundled_exiftool()` lookup for a future PyInstaller build — ignore it until one exists.)
- **exiftool invocation:** batch JSON with `-j -n -config "" -m -charset filename=utf8`. `-config ""` ignores the user's `~/.ExifTool_config` (output stability); `-n` gives numeric values; `-m` keeps one bad file from aborting the batch. **Do NOT add `-f`**: missing EXIF fields must yield `None` in manifest entries (acceptance requirement), not `-`.
- Structure: `exiftool.py` (binary wrapper — only module that shells out), `ingest.py` (manifest building, enums/dataclasses, and directory summary), `scoring.py` (embedded RAW thumbnail fast path, tile sharpness, exposure, Tenengrad metrics, `estimated_ev`, perceptual hash), `clustering.py` (pure-stdlib `DisjointSet`, `cluster_manifest()`, time/pHash grouping, exposure/focus bracket classifiers, review routing & summaries; wired into CLI; never imports `numpy`, `PIL`, `rawpy`, or `imagehash`), `log.py` (run-log rotation, group summary formatting, and reports), `cli.py` (argparse and `main()`), `constants.py` (extension lists, preview settings, and clustering tolerances).
- **Clustering invariants & v1 caveats:** bracket classifiers run strictly on **original time bursts** before pHash merges, and pHash links never mutate bracket verdicts. All triggered review reasons are retained in `review_reasons` (never clobbering scoring `review_flags`), with primary `review_reason` precedence `near_bracket_2frame → motion_blur → behavior_inconclusive → sharpness_margin`. Accepted v1 trade-offs: single-linkage pHash chaining (`A~B`, `B~C` merges `A, B, C` even if `dist(A, C) > threshold`); focus-breathing scale drift and LENR 2× dark-frame bridging are deferred post-v1.
- **Run log:** route all run-log writes through `log.py` (`write_run_log`). Every successful run — dry-run and scored — writes `logs/photo-cull.log` (header with timestamp/args/platform/Python, full per-entry detail regardless of verbosity, footer with totals and elapsed time); scored runs add `Groups:` summary lines and per-entry clustering + bidirectional pHash links, while dry runs stay unscored and unclustered. Any existing log is rotated to `logs/backups/photo-cull-<mtime>.log` first. `logs/` is gitignored. A failed exiftool run exits before any log is written.
- **CLI output:** `-n/--dry-run` prints the dry-run report and exits without scoring or clustering; a default run scores, clusters, and prints directory + `Groups:` summaries; `-v/--verbose` prints the full manifest (adding per-entry clustering fields on scored runs). `-T/--threshold` is parsed but not applied. In `scoring.py`, review flags use tail fractions ≥ 0.30 and the 0.8 exposure-fit factor applies at ≥ 0.50.

## Work Tracking

Development is tracked in Linear, but current issue assignments and stage status are not verifiable from this repository snapshot. Check Linear before assuming the next task or issue number. Ingest, scoring, and clustering (including CLI and run-log wiring) are implemented; export, config files, and LLM escalation are not yet implemented.
