import argparse
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from photo_cull.clustering import (
    ClusterSummary,
    _combine_burst_classifications,
    _compute_sharpness_margin,
    _select_primary_review_reason,
    cluster_manifest,
)
from photo_cull.ingest import (
    BracketExif,
    BracketVerdict,
    FileType,
    GroupBasis,
    ManifestEntry,
    ReviewFlag,
    ReviewReason,
    ScoreStatus,
)
from photo_cull.log import (
    build_manifest_report,
    format_group_summary_lines,
    write_run_log,
)

FLAT_TILES = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0)
FOCUS_PEAKS = (0, 0, 0, 2, 2, 2, 4, 4, 4)


def make_entry(
    path: str,
    capture_time: str | None,
    *,
    exposure_seconds: float = 0.01,
    exposure_compensation: float | None = 0.0,
    iso: int = 100,
    aperture: float = 8.0,
    phash: str | None = "0000000000000000",
    sharpness: float | None = 100.0,
    exposure_fit: float = 1.0,
    tile_laplacian_variances: tuple[float, ...] | None = FLAT_TILES,
    bracket_exif: BracketExif | None = None,
    review_flags: frozenset[ReviewFlag] | None = frozenset(),
    score_status: ScoreStatus | None = ScoreStatus.SCORED,
) -> ManifestEntry:
    composite = (
        sharpness * exposure_fit
        if sharpness is not None and score_status is ScoreStatus.SCORED
        else None
    )
    return ManifestEntry(
        aperture=aperture,
        capture_time=capture_time,
        exposure_seconds=exposure_seconds,
        file_type=FileType.RAW,
        iso=iso,
        path=path,
        subsec_seconds=None,
        bracket_exif=bracket_exif,
        composite_score=composite,
        exposure_compensation=exposure_compensation,
        exposure_fit=exposure_fit,
        phash=phash,
        preview_median_luma=127.0,
        preview_near_black_fraction=0.0,
        preview_near_white_fraction=0.0,
        review_flags=review_flags,
        score_status=score_status,
        sharpness=sharpness,
        tile_laplacian_variances=tile_laplacian_variances,
    )


def make_exposure_burst(
    root: Path,
    start: datetime,
    *,
    sharpness_values: tuple[float, ...] = (120.0, 90.0, 70.0),
    phash: str = "0000000000000000",
    prefix: str = "exp",
    direct_exif: bool = True,
) -> list[ManifestEntry]:
    exposures = (0.005, 0.01, 0.02)
    comps = (-1.0, 0.0, 1.0)
    exif = BracketExif(has_direct_exposure_bracket=True) if direct_exif else None
    return [
        make_entry(
            str(root / f"{prefix}_{idx}.arw"),
            (start + timedelta(seconds=idx * 0.5)).isoformat(),
            exposure_seconds=exposures[idx],
            exposure_compensation=comps[idx],
            phash=phash,
            sharpness=sharpness_values[idx],
            bracket_exif=exif,
        )
        for idx in range(3)
    ]


def make_focus_burst(
    root: Path,
    start: datetime,
    *,
    phash: str = "ffffffffffffffff",
    prefix: str = "focus",
) -> list[ManifestEntry]:
    return [
        make_entry(
            str(root / f"{prefix}_{frame}.arw"),
            (start + timedelta(seconds=frame * 0.5)).isoformat(),
            exposure_seconds=0.01,
            exposure_compensation=0.0,
            phash=phash,
            sharpness=100.0 - frame * 15.0,
            tile_laplacian_variances=tuple(
                float(100 - 20 * abs(frame - peak)) for peak in FOCUS_PEAKS
            ),
        )
        for frame in range(5)
    ]


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        (frozenset(), None),
        (frozenset({ReviewReason.SHARPNESS_MARGIN}), ReviewReason.SHARPNESS_MARGIN),
        (
            frozenset(
                {ReviewReason.SHARPNESS_MARGIN, ReviewReason.BEHAVIOR_INCONCLUSIVE}
            ),
            ReviewReason.BEHAVIOR_INCONCLUSIVE,
        ),
        (
            frozenset(
                {
                    ReviewReason.SHARPNESS_MARGIN,
                    ReviewReason.BEHAVIOR_INCONCLUSIVE,
                    ReviewReason.MOTION_BLUR,
                }
            ),
            ReviewReason.MOTION_BLUR,
        ),
        (
            frozenset(
                {
                    ReviewReason.SHARPNESS_MARGIN,
                    ReviewReason.BEHAVIOR_INCONCLUSIVE,
                    ReviewReason.MOTION_BLUR,
                    ReviewReason.NEAR_BRACKET_2FRAME,
                }
            ),
            ReviewReason.NEAR_BRACKET_2FRAME,
        ),
    ],
)
def test_select_primary_review_reason_precedence(
    reasons: frozenset[ReviewReason],
    expected: ReviewReason | None,
) -> None:
    assert _select_primary_review_reason(reasons) is expected


def test_select_primary_review_reason_accepts_generator() -> None:
    gen = (
        reason
        for reason in (
            ReviewReason.SHARPNESS_MARGIN,
            ReviewReason.MOTION_BLUR,
        )
    )
    assert _select_primary_review_reason(gen) is ReviewReason.MOTION_BLUR


@pytest.mark.parametrize(
    ("exposure_result", "focus_result", "expected"),
    [
        ((None, None), (None, None), (None, frozenset())),
        (
            (BracketVerdict.EXPOSURE, None),
            (None, None),
            (BracketVerdict.EXPOSURE, frozenset()),
        ),
        (
            (None, None),
            (BracketVerdict.FOCUS, None),
            (BracketVerdict.FOCUS, frozenset()),
        ),
        (
            (BracketVerdict.EXPOSURE, None),
            (BracketVerdict.FOCUS, None),
            (None, frozenset({ReviewReason.BEHAVIOR_INCONCLUSIVE})),
        ),
        (
            (BracketVerdict.EXPOSURE, None),
            (None, ReviewReason.MOTION_BLUR),
            (None, frozenset({ReviewReason.MOTION_BLUR})),
        ),
        (
            (None, ReviewReason.NEAR_BRACKET_2FRAME),
            (BracketVerdict.FOCUS, None),
            (None, frozenset({ReviewReason.NEAR_BRACKET_2FRAME})),
        ),
        (
            (None, ReviewReason.BEHAVIOR_INCONCLUSIVE),
            (None, ReviewReason.MOTION_BLUR),
            (
                None,
                frozenset(
                    {
                        ReviewReason.BEHAVIOR_INCONCLUSIVE,
                        ReviewReason.MOTION_BLUR,
                    }
                ),
            ),
        ),
    ],
)
def test_combine_burst_classifications(
    exposure_result: tuple[BracketVerdict | None, ReviewReason | None],
    focus_result: tuple[BracketVerdict | None, ReviewReason | None],
    expected: tuple[BracketVerdict | None, frozenset[ReviewReason]],
) -> None:
    assert _combine_burst_classifications(exposure_result, focus_result) == expected


def test_compute_sharpness_margin_standard_and_zero_second() -> None:
    entries = [
        make_entry("a.arw", "2024-01-01T10:00:00", sharpness=100.0),
        make_entry("b.arw", "2024-01-01T10:00:01", sharpness=85.0),
        make_entry("c.arw", "2024-01-01T10:00:02", sharpness=40.0),
    ]
    assert _compute_sharpness_margin(entries) == pytest.approx(0.15)

    zero_second = [
        make_entry("a.arw", "2024-01-01T10:00:00", sharpness=50.0),
        make_entry("b.arw", "2024-01-01T10:00:01", sharpness=0.0),
    ]
    assert _compute_sharpness_margin(zero_second) == pytest.approx(1.0)


@pytest.mark.parametrize(
    "values",
    [
        [],
        [100.0],
        [0.0, 0.0],
        [100.0, None],
        [100.0, float("nan")],
        [100.0, float("inf")],
        [100.0, -5.0],
    ],
)
def test_compute_sharpness_margin_invalid_or_insufficient(
    values: list[float | None],
) -> None:
    entries = [
        make_entry(
            f"{idx}.arw",
            f"2024-01-01T10:00:0{idx}",
            sharpness=value,
        )
        for idx, value in enumerate(values)
    ]
    assert _compute_sharpness_margin(entries) is None


def test_compute_sharpness_margin_uses_sharpness_not_composite() -> None:
    entries = [
        make_entry(
            "clipped.arw",
            "2024-01-01T10:00:00",
            sharpness=100.0,
            exposure_fit=0.8,
        ),
        make_entry(
            "other.arw",
            "2024-01-01T10:00:01",
            sharpness=80.0,
            exposure_fit=1.0,
        ),
    ]
    assert entries[0].composite_score == pytest.approx(80.0)
    assert entries[1].composite_score == pytest.approx(80.0)
    assert _compute_sharpness_margin(entries) == pytest.approx(0.20)


def test_cluster_manifest_empty() -> None:
    assert cluster_manifest([]) == ClusterSummary(groups=(), phash_links=())


def test_cluster_manifest_capstone_mixed_shoot(tmp_path: Path) -> None:
    exposure = make_exposure_burst(
        tmp_path,
        datetime(2024, 1, 1, 10, 0, 0),
        sharpness_values=(120.0, 90.0, 70.0),
        phash="0000000000000000",
    )
    linked_singleton = make_entry(
        str(tmp_path / "later_dup.arw"),
        "2024-01-01T10:10:00",
        phash="000000000000000f",
        sharpness=50.0,
    )
    focus = make_focus_burst(
        tmp_path,
        datetime(2024, 1, 1, 10, 2, 0),
        phash="ffffffffffffffff",
    )
    undated = make_entry(
        str(tmp_path / "undated.arw"),
        None,
        phash="0f0f0f0f0f0f0f0f",
        sharpness=60.0,
    )
    manifest = [*exposure, linked_singleton, *focus, undated]

    summary = cluster_manifest(manifest, burst_window_sec=1.5, hamming_threshold=10)

    assert len(summary.groups) == 3
    assert summary.phash_links == ((0, 3, 4),)

    exp_group, focus_group, undated_group = summary.groups
    assert exp_group.group_id == 0
    assert exp_group.basis is GroupBasis.PHASH
    assert exp_group.bracket_verdicts == (BracketVerdict.EXPOSURE,)
    assert exp_group.review_reasons == frozenset()
    assert exp_group.primary_review_reason is None
    assert exp_group.sharpness_margin == pytest.approx(0.25)

    for entry in exposure:
        assert entry.group_id == 0
        assert entry.group_basis is GroupBasis.PHASH
        assert entry.bracket_verdict is BracketVerdict.EXPOSURE
    assert linked_singleton.group_id == 0
    assert linked_singleton.group_basis is GroupBasis.PHASH
    assert linked_singleton.bracket_verdict is None

    assert focus_group.group_id == 1
    assert focus_group.basis is GroupBasis.TIME
    assert focus_group.bracket_verdicts == (BracketVerdict.FOCUS,)
    for entry in focus:
        assert entry.group_id == 1
        assert entry.group_basis is GroupBasis.TIME
        assert entry.bracket_verdict is BracketVerdict.FOCUS

    assert undated_group.group_id == 2
    assert undated_group.basis is None
    assert undated_group.bracket_verdicts == ()
    assert undated_group.sharpness_margin is None
    assert undated.group_id == 2
    assert undated.group_basis is None


def test_cluster_manifest_close_margin_coexists_with_verdict_and_near_bracket(
    tmp_path: Path,
) -> None:
    exposure = make_exposure_burst(
        tmp_path,
        datetime(2024, 1, 1, 10, 0, 0),
        sharpness_values=(100.0, 95.0, 80.0),
        phash="0000000000000000",
    )
    near_pair = [
        make_entry(
            str(tmp_path / "pair_0.arw"),
            "2024-01-01T10:05:00",
            exposure_compensation=-1.0,
            exposure_seconds=0.005,
            phash="f0f0f0f0f0f0f0f0",
            sharpness=100.0,
        ),
        make_entry(
            str(tmp_path / "pair_1.arw"),
            "2024-01-01T10:05:00",
            exposure_compensation=0.0,
            exposure_seconds=0.01,
            phash="f0f0f0f0f0f0f0f0",
            sharpness=96.0,
        ),
    ]
    manifest = [*exposure, *near_pair]

    summary = cluster_manifest(manifest, sharpness_margin_threshold=0.10)

    exp_group, pair_group = summary.groups
    assert exp_group.bracket_verdicts == (BracketVerdict.EXPOSURE,)
    assert exp_group.review_reasons == frozenset({ReviewReason.SHARPNESS_MARGIN})
    assert exp_group.primary_review_reason is ReviewReason.SHARPNESS_MARGIN
    for entry in exposure:
        assert entry.bracket_verdict is BracketVerdict.EXPOSURE
        assert entry.review_reasons == frozenset({ReviewReason.SHARPNESS_MARGIN})
        assert entry.review_reason is ReviewReason.SHARPNESS_MARGIN

    assert pair_group.bracket_verdicts == ()
    assert pair_group.review_reasons == frozenset(
        {ReviewReason.NEAR_BRACKET_2FRAME, ReviewReason.SHARPNESS_MARGIN}
    )
    assert pair_group.primary_review_reason is ReviewReason.NEAR_BRACKET_2FRAME
    for entry in near_pair:
        assert entry.bracket_verdict is None
        assert entry.review_reasons == frozenset(
            {ReviewReason.NEAR_BRACKET_2FRAME, ReviewReason.SHARPNESS_MARGIN}
        )
        assert entry.review_reason is ReviewReason.NEAR_BRACKET_2FRAME


def test_cluster_manifest_preserves_review_flags_and_is_idempotent_on_rerun(
    tmp_path: Path,
) -> None:
    exposure = make_exposure_burst(
        tmp_path,
        datetime(2024, 1, 1, 10, 0, 0),
        sharpness_values=(100.0, 95.0, 80.0),
        phash="0000000000000000",
    )
    exposure[0].review_flags = frozenset({ReviewFlag.NEAR_BLACK})
    exposure[2].review_flags = frozenset({ReviewFlag.NEAR_WHITE})

    first = cluster_manifest(manifest=exposure, burst_window_sec=1.5)
    assert first.groups[0].bracket_verdicts == (BracketVerdict.EXPOSURE,)
    assert exposure[0].review_flags == frozenset({ReviewFlag.NEAR_BLACK})
    assert exposure[2].review_flags == frozenset({ReviewFlag.NEAR_WHITE})

    second = cluster_manifest(
        manifest=exposure,
        burst_window_sec=0.1,
        hamming_threshold=0,
        sharpness_margin_threshold=0.01,
    )
    # With hamming_threshold=0 the entries still stay linked via identical pHash,
    # while stale SHARPNESS_MARGIN from the 0.10 run must be cleared.
    assert second.groups[0].review_reasons == frozenset()
    assert exposure[0].review_reason is None
    assert exposure[0].review_reasons == frozenset()
    assert exposure[0].bracket_verdict is None
    assert exposure[0].review_flags == frozenset({ReviewFlag.NEAR_BLACK})
    assert exposure[2].review_flags == frozenset({ReviewFlag.NEAR_WHITE})


def test_cluster_manifest_exposure_min_photos_does_not_raise_focus_min_photos(
    tmp_path: Path,
) -> None:
    focus = make_focus_burst(tmp_path, datetime(2024, 1, 1, 10, 0, 0))
    summary = cluster_manifest(focus, exposure_bracket_min_photos=6)
    assert summary.groups[0].bracket_verdicts == (BracketVerdict.FOCUS,)
    assert all(entry.bracket_verdict is BracketVerdict.FOCUS for entry in focus)


def test_log_dry_run_omits_clustering_sections(tmp_path: Path) -> None:
    entry = make_entry(
        str(tmp_path / "shot.arw"),
        "2024-01-01T10:00:00",
        sharpness=None,
        score_status=None,
    )
    report = "\n".join(
        build_manifest_report([entry], tmp_path, scored=False, cluster_summary=None)
    )
    assert "Dry run manifest contains 1 photos" in report
    assert "Groups:" not in report
    assert "Group ID:" not in report
    assert "pHash links:" not in report


def test_log_clustered_scored_run_includes_groups_and_phash_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    src_dir = tmp_path / "shoot"
    src_dir.mkdir()
    pair = [
        make_entry(
            str(src_dir / "a.arw"),
            "2024-01-01T10:00:00",
            exposure_compensation=-1.0,
            exposure_seconds=0.005,
            phash="0000000000000000",
            sharpness=100.0,
        ),
        make_entry(
            str(src_dir / "b.arw"),
            "2024-01-01T10:00:00",
            exposure_compensation=0.0,
            exposure_seconds=0.01,
            phash="0000000000000000",
            sharpness=95.0,
        ),
    ]
    dup = make_entry(
        str(src_dir / "dup.arw"),
        "2024-01-01T10:15:00",
        exposure_compensation=0.0,
        exposure_seconds=0.01,
        phash="000000000000000f",
        sharpness=60.0,
    )
    manifest = [*pair, dup]
    summary = cluster_manifest(manifest, burst_window_sec=1.5, hamming_threshold=10)

    group_lines = format_group_summary_lines(summary)
    assert group_lines == [
        "Groups:",
        (
            "Group 0: basis=phash count=3 bracket=none "
            "review=near_bracket_2frame "
            "reasons=[near_bracket_2frame, sharpness_margin] "
            "margin=0.0500 (5.0%)"
        ),
    ]

    args = argparse.Namespace(src_dir=str(src_dir), dry_run=False, verbose=False)
    log_path = write_run_log(
        manifest,
        src_dir,
        args,
        scored=True,
        elapsed_seconds=0.25,
        cluster_summary=summary,
    )
    content = log_path.read_text(encoding="utf-8")

    assert "Groups:\nGroup 0: basis=phash count=3" in content
    assert "Group ID: 0\nGroup basis: phash\n" in content
    assert "Review reason: near_bracket_2frame\n" in content
    assert "Review reasons: near_bracket_2frame, sharpness_margin\n" in content
    assert "pHash links: dup.arw (hamming=4)\n" in content
    assert "pHash links: a.arw (hamming=4)\n" in content
    assert "Total photos: 3\nElapsed: 0.25 s\n" in content
