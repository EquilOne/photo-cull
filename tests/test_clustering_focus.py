from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from typing import cast

import pytest

from photo_cull.clustering import (
    _anisotropy_ratio,
    _classify_focus_burst,
    _unimodal_peak_index,
    assign_groups,
    group_time_bursts,
    merge_bursts_by_phash,
)
from photo_cull.ingest import (
    BracketExif,
    BracketVerdict,
    FileType,
    GroupBasis,
    ManifestEntry,
    ReviewReason,
)

FOCUS = (BracketVerdict.FOCUS, None)
INCONCLUSIVE = (None, ReviewReason.BEHAVIOR_INCONCLUSIVE)
MOTION = (None, ReviewReason.MOTION_BLUR)
NEAR = (None, ReviewReason.NEAR_BRACKET_2FRAME)
ROW_PEAKS = (0, 0, 0, 2, 2, 2, 4, 4, 4)


def make_burst(
    peaks: tuple[int, ...] = ROW_PEAKS, *, focus_exif: bool = False
) -> list[ManifestEntry]:
    return [
        ManifestEntry(
            aperture=8.0,
            capture_time=(datetime(2024, 1, 1) + timedelta(seconds=frame)).isoformat(),
            exposure_seconds=0.01,
            file_type=FileType.RAW,
            iso=100,
            path=f"{frame}.raw",
            subsec_seconds=None,
            phash="0000000000000000",
            bracket_exif=BracketExif(is_focus_bracket=True) if focus_exif else None,
            tile_laplacian_variances=tuple(
                float(100 - 20 * abs(frame - peak)) for peak in peaks
            ),
        )
        for frame in range(5)
    ]


def set_curve(entries: list[ManifestEntry], tile: int, curve: list[float]) -> None:
    for entry, value in zip(entries, curve, strict=True):
        assert entry.tile_laplacian_variances is not None
        values = list(entry.tile_laplacian_variances)
        values[tile] = value
        entry.tile_laplacian_variances = tuple(values)


def set_tile_value(entry: ManifestEntry, tile: int, value: float | None) -> None:
    assert entry.tile_laplacian_variances is not None
    values = list(entry.tile_laplacian_variances)
    values[tile] = cast(float, value)
    entry.tile_laplacian_variances = tuple(values)


@pytest.mark.parametrize(
    "peaks",
    [
        ROW_PEAKS,
        (4, 4, 4, 2, 2, 2, 0, 0, 0),
        (4, 2, 0, 3, 1, 4, 2, 0, 3),
        (0, 2, 4, 1, 3, 0, 2, 4, 1),
    ],
)
def test_clean_focus_sweeps(peaks: tuple[int, ...]) -> None:
    assert _classify_focus_burst(make_burst(peaks)) == FOCUS


def test_global_winner_is_ordinary_without_focus_exif() -> None:
    assert _classify_focus_burst(make_burst((2,) * 9)) == (None, None)
    assert _classify_focus_burst(make_burst((2,) * 9, focus_exif=True)) == INCONCLUSIVE


def test_ordinary_handheld_jitter_returns_none() -> None:
    jitter_curves = [
        [85.8, 81.0, 77.5, 72.6, 68.8, 77.4, 76.7],
        [177.2, 143.6, 116.9, 112.9, 183.0, 211.3, 226.2],
        [187.7, 179.8, 163.7, 151.3, 144.5, 170.8, 178.6],
        [258.4, 253.1, 259.6, 246.2, 240.5, 266.5, 249.1],
        [362.9, 376.6, 390.3, 381.0, 342.2, 345.0, 306.6],
        [183.0, 177.1, 187.8, 179.6, 186.5, 203.3, 169.8],
        [92.5, 100.7, 100.1, 102.4, 92.3, 80.7, 96.4],
        [140.4, 147.1, 140.8, 140.2, 117.2, 104.9, 146.8],
        [56.4, 59.9, 63.8, 67.6, 77.1, 66.3, 56.6],
    ]
    entries = [
        ManifestEntry(
            aperture=8.0,
            capture_time=(datetime(2024, 1, 1) + timedelta(seconds=frame)).isoformat(),
            exposure_seconds=0.0025,
            file_type=FileType.RAW,
            iso=100,
            path=f"{frame}.raw",
            subsec_seconds=None,
            phash="0000000000000000",
            tile_laplacian_variances=tuple(
                jitter_curves[tile][frame] for tile in range(9)
            ),
        )
        for frame in range(7)
    ]
    assert _classify_focus_burst(entries) == (None, None)


@pytest.mark.parametrize(
    "curve",
    [
        [9.0, 2.0, 2.0, 9.0, 2.0],
        [2.0, 9.0, 3.0, 8.0, 1.0],
        [2.0, 4.0, 3.0, 7.0, 1.0],
        [2.0, 9.0, 9.0, 1.0, 1.0],
        [2.0, 9.0, 9.0, 4.0, 1.0],
    ],
)
def test_hunting_and_tied_peaks_route_to_review(curve: list[float]) -> None:
    entries = make_burst()
    for tile in range(9):
        set_curve(entries, tile, curve)
    assert _unimodal_peak_index(curve, 0.1) is None
    assert _classify_focus_burst(entries) == INCONCLUSIVE


def test_one_bad_informative_tile_disqualifies_sweep() -> None:
    entries = make_burst()
    set_curve(entries, 0, [2, 9, 3, 8, 1])
    assert _classify_focus_burst(entries) == INCONCLUSIVE


def test_peak_prominence_endpoints_and_small_sensor_noise() -> None:
    assert _unimodal_peak_index([100, 80, 60, 40, 20], 0.1) == 0
    assert _unimodal_peak_index([20, 40, 60, 80, 100], 0.1) == 4
    assert _unimodal_peak_index([100, 90, 91, 60, 40], 0.1) == 0
    assert _unimodal_peak_index([2, 9, 8.5], 0.1) is None
    assert _unimodal_peak_index([100, 95, 92], 0.1) is None
    assert _unimodal_peak_index([0, 0], 0.1) is None


def test_constant_directional_texture_is_not_motion() -> None:
    entries = make_burst()
    for entry in entries:
        entry.tile_tenengrad_horiz_strengths = (400.0,) * 9
        entry.tile_tenengrad_vert_strengths = (100.0,) * 9
    assert _anisotropy_ratio(400, 100) == 4.0
    assert _anisotropy_ratio(0, 0) == 0.0
    assert _classify_focus_burst(entries) == FOCUS


@pytest.mark.parametrize("hunting", [False, True])
def test_directional_shake_takes_precedence(hunting: bool) -> None:
    entries = make_burst()
    for tile in range(9):
        set_curve(entries, tile, [800, 800, 800, 800, 800])
    if hunting:
        for tile in (2, 3, 4):
            set_curve(entries, tile, [900, 200, 200, 900, 200])
    for entry in entries:
        entry.tile_tenengrad_horiz_strengths = (100.0,) * 9
        entry.tile_tenengrad_vert_strengths = (100.0,) * 9
    set_tile_value(entries[2], 0, 500.0)
    set_tile_value(entries[2], 1, 500.0)
    entries[2].tile_tenengrad_horiz_strengths = (20.0, 20.0) + (100.0,) * 7
    entries[2].tile_tenengrad_vert_strengths = (120.0, 120.0) + (100.0,) * 7
    assert _classify_focus_burst(entries) == MOTION
    assert _classify_focus_burst(entries, min_motion_tiles=3) != MOTION


def test_axis_flip_shake_is_detected() -> None:
    entries = make_burst()
    for tile in range(9):
        set_curve(entries, tile, [800, 800, 800, 800, 800])
    for entry in entries:
        entry.tile_tenengrad_horiz_strengths = (400.0,) * 9
        entry.tile_tenengrad_vert_strengths = (100.0,) * 9
    # 90-degree flip: unsigned max/min stays 4.0, directed h/v flips 4.0 -> 0.25 (16x)
    set_tile_value(entries[2], 0, 500.0)
    set_tile_value(entries[2], 1, 500.0)
    entries[2].tile_tenengrad_horiz_strengths = (25.0, 25.0) + (400.0,) * 7
    entries[2].tile_tenengrad_vert_strengths = (100.0, 100.0) + (100.0,) * 7
    assert _classify_focus_burst(entries) == MOTION


def test_zero_energy_blank_tile_does_not_trigger_motion() -> None:
    entries = make_burst()
    for entry in entries:
        entry.tile_tenengrad_horiz_strengths = (100.0,) * 9
        entry.tile_tenengrad_vert_strengths = (100.0,) * 9
    entries[2].tile_tenengrad_horiz_strengths = (0.0, 0.0) + (100.0,) * 7
    entries[2].tile_tenengrad_vert_strengths = (0.0, 0.0) + (100.0,) * 7
    set_tile_value(entries[2], 0, 0.0)
    set_tile_value(entries[2], 1, 0.0)
    assert _classify_focus_burst(entries) != MOTION


def test_motion_requires_sharpness_drop_and_handles_missing_arrays() -> None:
    entries = make_burst()
    for entry in entries:
        entry.tile_tenengrad_horiz_strengths = (100.0,) * 9
        entry.tile_tenengrad_vert_strengths = (100.0,) * 9
    entries[2].tile_tenengrad_horiz_strengths = (600.0,) * 9
    for tile in range(9):
        set_tile_value(entries[2], tile, 100.0)
    assert _classify_focus_burst(entries) != MOTION
    entries[0].tile_tenengrad_vert_strengths = None
    assert _classify_focus_burst(entries) != MOTION


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("exposure_seconds", 0.012, FOCUS),
        ("exposure_seconds", 0.02, INCONCLUSIVE),
        ("iso", 150, INCONCLUSIVE),
        ("aperture", 11.0, INCONCLUSIVE),
        ("exposure_compensation", 0.5, INCONCLUSIVE),
        ("estimated_ev", 1.2, INCONCLUSIVE),
    ],
)
def test_exposure_stability(
    field: str,
    value: float,
    expected: tuple[BracketVerdict | None, ReviewReason | None],
) -> None:
    entries = make_burst()
    for entry in entries:
        entry.exposure_compensation = 0.0
        entry.estimated_ev = 0.0
    setattr(entries[-1], field, value)
    assert _classify_focus_burst(entries) == expected


def test_actual_exposure_seconds_preferred_for_constant_ev() -> None:
    entries = make_burst()
    # Nominal exposure jumps > 0.3 EV, but actual SonyExposureTime2 is constant
    for i, entry in enumerate(entries):
        entry.exposure_seconds = 10.0 if i % 2 == 0 else 13.0
        entry.actual_exposure_seconds = 10.5
    assert _classify_focus_burst(entries) == FOCUS


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("exposure_seconds", None),
        ("exposure_seconds", 0.0),
        ("exposure_seconds", float("nan")),
        ("exposure_seconds", float("inf")),
        ("iso", None),
        ("iso", 0),
        ("aperture", None),
        ("aperture", 0.0),
        ("aperture", float("inf")),
    ],
)
@pytest.mark.parametrize("focus_exif", [False, True])
def test_invalid_exposure(field: str, value: float | None, focus_exif: bool) -> None:
    entries = make_burst(focus_exif=focus_exif)
    setattr(entries[0], field, value)
    assert _classify_focus_burst(entries) == INCONCLUSIVE


def test_extreme_finite_settings_do_not_overflow() -> None:
    entries = make_burst()
    for entry in entries:
        entry.exposure_seconds = 1e308
        entry.aperture = 1e-308
    assert _classify_focus_burst(entries) == FOCUS


@pytest.mark.parametrize("count", [0, 1, 2])
@pytest.mark.parametrize("focus_exif", [False, True])
def test_informative_tile_count(count: int, focus_exif: bool) -> None:
    entries = make_burst(focus_exif=focus_exif)
    for tile in range(count, 9):
        set_curve(entries, tile, [100.0] * 5)
    expected = INCONCLUSIVE if focus_exif else (None, None)
    assert _classify_focus_burst(entries) == expected


def test_unscorable_tiles_are_skipped() -> None:
    entries = make_burst()
    set_tile_value(entries[0], 0, float("nan"))
    set_tile_value(entries[0], 1, None)
    assert _classify_focus_burst(entries) == FOCUS
    for tile in range(2, 7):
        set_tile_value(entries[1], tile, -1.0)
    assert _classify_focus_burst(entries) == (None, None)
    for entry in entries:
        entry.bracket_exif = BracketExif(is_focus_bracket=True)
    assert _classify_focus_burst(entries) == INCONCLUSIVE


def test_missing_or_short_laplacian_arrays() -> None:
    entries = make_burst(focus_exif=True)
    entries[0].tile_laplacian_variances = None
    assert _classify_focus_burst(entries) == INCONCLUSIVE
    entries[0].tile_laplacian_variances = (1.0,) * 8
    assert _classify_focus_burst(entries) == INCONCLUSIVE


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("preview_near_white_fraction", 0.30, FOCUS),
        ("preview_near_white_fraction", 0.60, INCONCLUSIVE),
        ("preview_near_black_fraction", 0.60, INCONCLUSIVE),
        ("preview_near_black_fraction", 0.50, INCONCLUSIVE),
    ],
)
def test_clipping_gate(
    field: str,
    value: float,
    expected: tuple[BracketVerdict | None, ReviewReason | None],
) -> None:
    entries = make_burst()
    setattr(entries[0], field, value)
    assert _classify_focus_burst(entries) == expected


def test_small_bursts() -> None:
    entries = make_burst()
    assert _classify_focus_burst([]) == (None, None)
    assert _classify_focus_burst(entries[:1]) == (None, None)
    assert _classify_focus_burst(entries[:2]) == NEAR
    flat = make_burst()
    for tile in range(9):
        set_curve(flat, tile, [100.0] * 5)
    for entry in flat:
        entry.sharpness = 100.0
    assert _classify_focus_burst(flat[:2]) == (None, None)
    flat[0].bracket_exif = BracketExif(is_focus_bracket=True)
    assert _classify_focus_burst(flat[:2]) == NEAR
    # Unscored 2-frame burst (missing tiles/sharpness) should not flag NEAR
    unscored = [
        replace(entries[0], tile_laplacian_variances=None, sharpness=None),
        replace(entries[1], tile_laplacian_variances=None, sharpness=None),
    ]
    assert _classify_focus_burst(unscored) == (None, None)
    # Plain sharp+blurry 2-shot burst (all tiles peak in frame 0) is not a focus sweep
    sharp_blur = [
        replace(entries[0], tile_laplacian_variances=(500.0,) * 9, sharpness=500.0),
        replace(entries[1], tile_laplacian_variances=(100.0,) * 9, sharpness=100.0),
    ]
    assert _classify_focus_burst(sharp_blur) == (None, None)


@pytest.mark.parametrize(
    "exif",
    [BracketExif(is_hdr_or_merged=True), BracketExif(is_wb_bracket=True)],
)
def test_excluded_metadata(exif: BracketExif) -> None:
    entries = make_burst()
    entries[0].bracket_exif = exif
    assert _classify_focus_burst(entries) == (None, None)
    entries[0].bracket_exif = replace(exif, is_focus_bracket=True)
    assert _classify_focus_burst(entries) == INCONCLUSIVE


def test_focus_and_exposure_exif_policy() -> None:
    entries = make_burst(focus_exif=True)
    assert _classify_focus_burst(entries) == FOCUS
    entries[0].bracket_exif = None
    assert _classify_focus_burst(entries) == INCONCLUSIVE
    for entry in entries:
        entry.bracket_exif = BracketExif(has_direct_exposure_bracket=True)
    assert _classify_focus_burst(entries) == (None, None)
    for entry in entries:
        entry.bracket_exif = BracketExif(
            has_direct_exposure_bracket=True, is_focus_bracket=True
        )
    assert _classify_focus_burst(entries) == INCONCLUSIVE
    assert _classify_focus_burst(make_burst((2,) * 9, focus_exif=True)) == INCONCLUSIVE
    flat = make_burst(focus_exif=True)
    for tile in range(9):
        set_curve(flat, tile, [100.0] * 5)
    assert _classify_focus_burst(flat) == INCONCLUSIVE


def test_order_and_purity() -> None:
    entries = make_burst()
    entries[0].group_id = 19
    entries[0].bracket_verdict = BracketVerdict.EXPOSURE
    entries[0].review_reason = ReviewReason.SHARPNESS_MARGIN
    shuffled = [entries[index] for index in (0, 2, 4, 1, 3)]
    before = deepcopy(shuffled)
    assert _classify_focus_burst(entries) == FOCUS
    assert _classify_focus_burst(shuffled) == FOCUS
    assert _classify_focus_burst(shuffled) == FOCUS
    assert shuffled == before


def test_order_with_subseconds_and_undated_entries() -> None:
    entries = make_burst()
    for frame, entry in enumerate(entries):
        entry.capture_time = "2024-01-01T00:00:00" if frame < 4 else None
        entry.subsec_seconds = frame / 10 if frame else None
    shuffled = [entries[index] for index in (4, 2, 0, 3, 1)]
    assert _classify_focus_burst(shuffled) == FOCUS


def test_original_time_bursts_survive_phash_merge() -> None:
    entries = make_burst()
    singleton = replace(
        entries[-1],
        path="later.raw",
        capture_time="2024-01-01T00:01:04",
    )
    manifest = [*entries, singleton]
    sets, bursts = group_time_bursts(manifest)
    assert bursts == [[0, 1, 2, 3, 4], [5]]
    sets, links = merge_bursts_by_phash(manifest, sets, bursts)
    assert assign_groups(manifest, sets, links) == [[0, 1, 2, 3, 4, 5]]
    assert all(entry.group_basis is GroupBasis.PHASH for entry in manifest)
    assert bursts == [[0, 1, 2, 3, 4], [5]]
    assert _classify_focus_burst([manifest[i] for i in bursts[0]]) == FOCUS
    assert _classify_focus_burst([manifest[i] for i in bursts[1]]) == (None, None)
