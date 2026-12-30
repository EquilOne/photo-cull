from datetime import datetime, timedelta
from itertools import pairwise

from photo_cull.clustering import (
    _is_long_exposure_continuation,
    assign_groups,
    group_time_bursts,
)
from photo_cull.constants import (
    CLOCK_JITTER_TOLERANCE_SECONDS,
    EXPOSURE_ROUNDING_TOLERANCE_RATIO,
)
from photo_cull.ingest import FileType, GroupBasis, ManifestEntry

SAME_HASH = "0000000000000000"
OTHER_HASH = "ffffffffffffffff"


def entry(
    name: str, elapsed: float, exposure: float, phash: str | None, make: str
) -> ManifestEntry:
    capture_time = datetime(2024, 1, 1) + timedelta(seconds=elapsed)
    return ManifestEntry(
        aperture=8.0,
        capture_time=capture_time.isoformat(),
        exposure_seconds=exposure,
        file_type=FileType.RAW,
        iso=100,
        path=name,
        subsec_seconds=None,
        make=make,
        phash=phash,
    )


def test_transitive_three_frame_burst() -> None:
    moments = (0.0, 0.9, 1.8)
    manifest = [
        entry(f"{i}.arw", moment, 0.01, SAME_HASH, "SONY")
        for i, moment in enumerate(moments)
    ]
    assert moments[-1] - moments[0] > 1.5
    assert all(b - a <= 1.5 for a, b in pairwise(moments))

    sets, bursts = group_time_bursts(manifest)

    assert bursts == [[0, 1, 2]]
    assert assign_groups(manifest, sets, []) == [[0, 1, 2]]
    assert [photo.group_basis for photo in manifest] == [GroupBasis.TIME] * 3


def test_sony_ladder_requires_current_exposure_shutter_end_bridge() -> None:
    exposures = (6.0, 10.0, 15.0, 22.0, 32.0)
    moments = (0.0, 10.8, 26.4, 49.4, 81.8)
    manifest = [
        entry(f"{i}.arw", moment, exposure, SAME_HASH, "SONY")
        for i, (moment, exposure) in enumerate(zip(moments, exposures, strict=True))
    ]
    for (start, end), (previous, current) in zip(
        pairwise(moments), pairwise(exposures), strict=True
    ):
        gap = end - start
        previous_tolerance = max(
            CLOCK_JITTER_TOLERANCE_SECONDS, EXPOSURE_ROUNDING_TOLERANCE_RATIO * previous
        )
        current_tolerance = max(
            CLOCK_JITTER_TOLERANCE_SECONDS, EXPOSURE_ROUNDING_TOLERANCE_RATIO * current
        )
        assert gap > 1.5
        assert gap - previous > 1.5 + previous_tolerance
        assert -current_tolerance <= gap - current <= 1.5 + current_tolerance

    sets, bursts = group_time_bursts(manifest)

    assert bursts == [[0, 1, 2, 3, 4]]
    assert assign_groups(manifest, sets, []) == [[0, 1, 2, 3, 4]]
    assert [photo.group_basis for photo in manifest] == [GroupBasis.TIME] * 5


def test_canon_kitchen_bedroom_fails_phash_check_in_long_exposure_helper() -> None:
    gap_sec = 32.0
    kitchen = entry("kitchen.cr3", 0.0, 0.01, SAME_HASH, "Canon")
    bedroom = entry("bedroom.cr3", gap_sec, 30.0, OTHER_HASH, "Canon")

    assert gap_sec > 1.5
    assert gap_sec - 30.0 > 1.5

    assert _is_long_exposure_continuation(kitchen, bedroom, gap_sec, 1.5, 10) is False

    matching_bedroom = entry("bedroom.cr3", gap_sec, 30.0, SAME_HASH, "Canon")
    assert (
        _is_long_exposure_continuation(kitchen, matching_bedroom, gap_sec, 1.5, 10)
        is True
    )

    hashless_kitchen = entry("kitchen.cr3", 0.0, 0.01, None, "Canon")
    hashless_bedroom = entry("bedroom.cr3", gap_sec, 30.0, None, "Canon")
    assert (
        _is_long_exposure_continuation(
            hashless_kitchen, hashless_bedroom, gap_sec, 1.5, 10
        )
        is True
    )


def test_canon_walk_over_burst_window_separates_by_timing() -> None:
    gap_sec = 5.0
    kitchen = entry("kitchen.cr3", 0.0, 0.01, SAME_HASH, "Canon")
    bedroom_same_hash = entry("bedroom.cr3", gap_sec, 30.0, SAME_HASH, "Canon")

    assert (
        _is_long_exposure_continuation(kitchen, bedroom_same_hash, gap_sec, 1.5, 10)
        is False
    )

    manifest = [
        kitchen,
        entry("bedroom.cr3", gap_sec, 30.0, OTHER_HASH, "Canon"),
    ]
    sets, bursts = group_time_bursts(manifest)

    assert bursts == [[0], [1]]
    assert assign_groups(manifest, sets, []) == [[0], [1]]
    assert [photo.group_basis for photo in manifest] == [None, None]


def test_canon_long_gap_continuation_checks_phash() -> None:
    manifest = [
        entry("kitchen.cr3", 0.0, 0.01, SAME_HASH, "Canon"),
        entry("bedroom.cr3", 30.0, 30.0, OTHER_HASH, "Canon"),
    ]

    sets, bursts = group_time_bursts(manifest)

    assert bursts == [[0], [1]]
    assert assign_groups(manifest, sets, []) == [[0], [1]]
    assert [photo.group_basis for photo in manifest] == [None, None]

    matching = [
        entry("kitchen.cr3", 0.0, 0.01, SAME_HASH, "Canon"),
        entry("bedroom.cr3", 30.0, 30.0, SAME_HASH, "Canon"),
    ]
    matching_sets, matching_bursts = group_time_bursts(matching)
    assert matching_bursts == [[0, 1]]
    assert assign_groups(matching, matching_sets, []) == [[0, 1]]
    assert [photo.group_basis for photo in matching] == [GroupBasis.TIME] * 2
