import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import correlation, median

from .constants import (
    CLOCK_JITTER_TOLERANCE_SECONDS,
    EXPOSURE_ROUNDING_TOLERANCE_RATIO,
)
from .ingest import BracketVerdict, EvSource, GroupBasis, ManifestEntry, ReviewReason


class DisjointSet:
    def __init__(self, n: int) -> None:
        self.parent: dict[int, int] = {i: i for i in range(n)}
        self.size: dict[int, int] = {i: 1 for i in range(n)}

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a == root_b:
            return
        if self.size[root_a] < self.size[root_b]:
            root_a, root_b = root_b, root_a
        self.parent[root_b] = root_a
        self.size[root_a] += self.size[root_b]

    def subsets(self) -> list[list[int]]:
        groups: dict[int, list[int]] = {}
        for i in self.parent:
            groups.setdefault(self.find(i), []).append(i)
        return list(groups.values())


def sort_manifest(manifest: list[ManifestEntry]) -> list[tuple[int, ManifestEntry]]:
    return sorted(enumerate(manifest), key=lambda pair: _entry_sort_key(*pair))


def sharpness_percentile_ranks(values: Sequence[float | None]) -> list[float | None]:
    ranks: list[float | None] = [None] * len(values)
    valid = [
        (idx, val)
        for idx, val in enumerate(values)
        if val is not None and math.isfinite(val)
    ]
    n = len(valid)
    if n == 0:
        return ranks
    if n == 1:
        ranks[valid[0][0]] = 0.5
        return ranks
    valid.sort(key=lambda pair: pair[1])
    start = 0
    while start < n:
        end = start
        while end + 1 < n and valid[end + 1][1] == valid[start][1]:
            end += 1
        tie_run = valid[start : end + 1]
        percentile = ((start + end) / 2.0) / (n - 1)
        for idx, _ in tie_run:
            ranks[idx] = percentile
        start = end + 1
    return ranks


def group_time_bursts(
    manifest: list[ManifestEntry],
    burst_window_sec: float = 1.5,
    hamming_threshold: int = 10,
) -> tuple[DisjointSet, list[list[int]]]:
    ordered = sort_manifest(manifest)
    disjoint_groups = DisjointSet(len(manifest))
    moments = [_parse_capture_datetime(entry) for _, entry in ordered]
    for i in range(1, len(ordered)):
        prev_idx, prev_entry = ordered[i - 1]
        curr_idx, curr_entry = ordered[i]
        prev_moment, curr_moment = moments[i - 1], moments[i]
        if curr_moment is None or prev_moment is None:
            continue
        gap_sec = (curr_moment - prev_moment).total_seconds()
        if gap_sec <= burst_window_sec or _is_long_exposure_continuation(
            prev_entry, curr_entry, gap_sec, burst_window_sec, hamming_threshold
        ):
            disjoint_groups.union(prev_idx, curr_idx)
    return disjoint_groups, disjoint_groups.subsets()


def merge_bursts_by_phash(
    manifest: list[ManifestEntry],
    disjoint_groups: DisjointSet,
    time_bursts: list[list[int]],
    hamming_threshold: int = 10,
) -> tuple[DisjointSet, list[tuple[int, int, int]]]:
    phash_links: list[tuple[int, int, int]] = []
    for i in range(len(time_bursts)):
        for j in range(i + 1, len(time_bursts)):
            if disjoint_groups.find(time_bursts[i][0]) == disjoint_groups.find(
                time_bursts[j][0]
            ):
                continue
            for a, b in itertools.product(time_bursts[i], time_bursts[j]):
                hash_a, hash_b = manifest[a].phash, manifest[b].phash
                if hash_a is None or hash_b is None:
                    continue
                dist = _compute_phash_distance(hash_a, hash_b)
                if dist <= hamming_threshold:
                    disjoint_groups.union(a, b)
                    phash_links.append((a, b, dist))
                    break
    return disjoint_groups, phash_links


def assign_groups(
    manifest: list[ManifestEntry],
    disjoint_groups: DisjointSet,
    phash_links: list[tuple[int, int, int]],
) -> list[list[int]]:
    groups = disjoint_groups.subsets()

    def group_sort_key(group: list[int]) -> tuple[bool, str, float, int]:
        keys = []
        for idx in group:
            keys.append(_entry_sort_key(idx, manifest[idx]))
        return min(keys)

    sorted_groups = sorted(groups, key=group_sort_key)
    phash_roots: set[int] = {disjoint_groups.find(a) for a, _, _ in phash_links}
    for group_id, group in enumerate(sorted_groups):
        if disjoint_groups.find(group[0]) in phash_roots:
            basis = GroupBasis.PHASH
        elif len(group) > 1:
            basis = GroupBasis.TIME
        else:
            basis = None

        for idx in group:
            manifest[idx].group_id = group_id
            manifest[idx].group_basis = basis
    return sorted_groups


@dataclass(frozen=True)
class _ExposureExifSummary:
    has_exclusion: bool
    all_direct_exposure: bool
    any_exposure_exif: bool


def _has_flat_sharpness(
    entries: list[ManifestEntry],
    *,
    max_relative_spread: float = 0.15,
    min_tile_rank_corr: float = 0.50,
) -> bool:
    unclipped = [
        e
        for e in entries
        if (e.preview_near_black_fraction or 0.0) < 0.50
        and (e.preview_near_white_fraction or 0.0) < 0.50
    ]
    candidates = unclipped if len(unclipped) >= 2 else entries
    if len(candidates) < 2:
        return False
    tile_frame_variances = [
        c.tile_laplacian_variances
        for c in candidates
        if c.tile_laplacian_variances is not None
    ]
    if len(tile_frame_variances) == len(candidates):
        ranked_frames: list[list[float]] = []
        for tiles in tile_frame_variances:
            ranked = [r for r in sharpness_percentile_ranks(tiles) if r is not None]
            if len(ranked) == len(tiles) and len(set(ranked)) > 1:
                ranked_frames.append(ranked)
        if len(ranked_frames) == len(candidates):
            corrs = [
                correlation(a, b) for a, b in itertools.combinations(ranked_frames, 2)
            ]
            return median(corrs) >= min_tile_rank_corr
    sharpness_fallbacks = [
        c.sharpness
        for c in candidates
        if c.sharpness is not None and math.isfinite(c.sharpness)
    ]
    if len(sharpness_fallbacks) != len(candidates):
        return False
    best = max(sharpness_fallbacks)
    if best <= 0:
        return False
    return (best - min(sharpness_fallbacks)) / best <= max_relative_spread


def _classify_exposure_burst(
    entries: list[ManifestEntry],
    *,
    min_photos: int = 3,
    max_relative_spread: float = 0.15,
    min_tile_rank_corr: float = 0.50,
) -> tuple[BracketVerdict | None, ReviewReason | None]:
    if len(entries) < 2:
        return (None, None)
    exif = _summarize_exposure_exif(entries)
    ev_source, ev_values = _choose_ev_source(entries)
    if exif.has_exclusion:
        if exif.any_exposure_exif:
            return (None, ReviewReason.BEHAVIOR_INCONCLUSIVE)
        return (None, None)
    if len(entries) == 2:
        has_distinct_ev = (
            ev_values is not None and abs(ev_values[1] - ev_values[0]) >= 0.3
        )
        if exif.any_exposure_exif or has_distinct_ev:
            return None, ReviewReason.NEAR_BRACKET_2FRAME
        return None, None
    if len(entries) < min_photos:
        return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
    has_ladder = (
        ev_source is not None
        and ev_values is not None
        and _is_geometric_ladder(ev_values, source=ev_source, min_photos=min_photos)
    )
    is_flat = _has_flat_sharpness(
        entries,
        max_relative_spread=max_relative_spread,
        min_tile_rank_corr=min_tile_rank_corr,
    )
    if exif.all_direct_exposure:
        if has_ladder and is_flat:
            return BracketVerdict.EXPOSURE, None
        return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
    if exif.any_exposure_exif:
        if has_ladder and is_flat and not _is_iso_only_change(entries):
            return BracketVerdict.EXPOSURE, None
        return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
    if has_ladder:
        if _is_iso_only_change(entries) or not is_flat:
            return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
        return BracketVerdict.EXPOSURE, None
    return None, None


def _summarize_exposure_exif(entries: list[ManifestEntry]) -> _ExposureExifSummary:

    has_exclusion = any(
        entry.bracket_exif is not None
        and (
            entry.bracket_exif.is_focus_bracket
            or entry.bracket_exif.is_hdr_or_merged
            or entry.bracket_exif.is_wb_bracket
        )
        for entry in entries
    )
    all_direct_exposure = bool(entries) and all(
        entry.bracket_exif is not None
        and entry.bracket_exif.has_direct_exposure_bracket
        for entry in entries
    )
    any_exposure_exif = any(
        entry.bracket_exif is not None
        and (
            entry.bracket_exif.has_direct_exposure_bracket
            or entry.bracket_exif.has_partial_exposure_bracket
        )
        for entry in entries
    )

    return _ExposureExifSummary(has_exclusion, all_direct_exposure, any_exposure_exif)


def _is_iso_only_change(entries: list[ManifestEntry]) -> bool:
    if not entries or any(
        entry.iso is None or entry.exposure_seconds is None or entry.aperture is None
        for entry in entries
    ):
        return False
    iso_varies = len({e.iso for e in entries}) > 1
    exposure_seconds_is_constant = len({e.exposure_seconds for e in entries}) == 1
    aperture_is_constant = len({e.aperture for e in entries}) == 1
    return all((iso_varies, exposure_seconds_is_constant, aperture_is_constant))


def _entry_sort_key(index: int, entry: ManifestEntry) -> tuple[bool, str, float, int]:
    return (
        entry.capture_time is None,
        entry.capture_time or "",
        entry.subsec_seconds if entry.subsec_seconds is not None else float("-inf"),
        index,
    )


def _compute_phash_distance(phash_a: str, phash_b: str) -> int:
    return (int(phash_a, 16) ^ int(phash_b, 16)).bit_count()


def _are_both_direct_exposure_brackets(
    prev_entry: ManifestEntry, curr_entry: ManifestEntry
) -> bool:
    if prev_entry.bracket_exif is None or curr_entry.bracket_exif is None:
        return False
    return (
        prev_entry.bracket_exif.has_direct_exposure_bracket
        and curr_entry.bracket_exif.has_direct_exposure_bracket
    )


def _parse_capture_datetime(entry: ManifestEntry) -> datetime | None:
    if entry.capture_time is None:
        return None
    return datetime.fromisoformat(entry.capture_time) + timedelta(
        seconds=entry.subsec_seconds or 0.0
    )


def _get_exposure_with_tolerance(entry: ManifestEntry) -> tuple[float, float]:
    if entry.actual_exposure_seconds is not None and entry.actual_exposure_seconds > 0:
        return entry.actual_exposure_seconds, CLOCK_JITTER_TOLERANCE_SECONDS
    if entry.exposure_seconds is not None and entry.exposure_seconds > 0:
        return entry.exposure_seconds, max(
            CLOCK_JITTER_TOLERANCE_SECONDS,
            EXPOSURE_ROUNDING_TOLERANCE_RATIO * entry.exposure_seconds,
        )
    return 0.0, 0.0


def _fits_idle_window(
    gap_sec: float,
    exposure_sec: float,
    tolerance_sec: float,
    burst_window_sec: float,
) -> bool:
    if exposure_sec <= 0.0:
        return False
    idle_sec = gap_sec - exposure_sec
    return -tolerance_sec <= idle_sec <= burst_window_sec + tolerance_sec


def _is_long_exposure_continuation(
    prev_entry: ManifestEntry,
    curr_entry: ManifestEntry,
    gap_sec: float,
    burst_window_sec: float,
    hamming_threshold: int,
) -> bool:
    prev_exposure, prev_tolerance = _get_exposure_with_tolerance(prev_entry)
    curr_exposure, curr_tolerance = _get_exposure_with_tolerance(curr_entry)

    fits_timing_window = _fits_idle_window(
        gap_sec, prev_exposure, prev_tolerance, burst_window_sec
    ) or _fits_idle_window(gap_sec, curr_exposure, curr_tolerance, burst_window_sec)
    if not fits_timing_window:
        return False

    if prev_entry.phash is not None and curr_entry.phash is not None:
        if (
            _compute_phash_distance(prev_entry.phash, curr_entry.phash)
            <= hamming_threshold
        ):
            return True
        return _are_both_direct_exposure_brackets(prev_entry, curr_entry)
    return True


def _choose_ev_source(
    entries: list[ManifestEntry],
) -> tuple[EvSource | None, list[float] | None]:
    if not entries:
        return None, None
    exif_values = [
        entry.exposure_compensation
        for entry in entries
        if entry.exposure_compensation is not None
        and math.isfinite(entry.exposure_compensation)
    ]
    estimated_ev_values = [
        entry.estimated_ev
        for entry in entries
        if entry.estimated_ev is not None and math.isfinite(entry.estimated_ev)
    ]
    if len(exif_values) == len(entries):
        return EvSource.EXIF, exif_values
    elif len(estimated_ev_values) == len(entries):
        return EvSource.ESTIMATED_EV, estimated_ev_values
    return None, None


def _is_geometric_ladder(
    values: list[float], *, source: EvSource, min_photos: int = 3
) -> bool:
    ordered = sorted(set(values))
    if len(ordered) < min_photos:
        return False
    diffs = [b - a for a, b in itertools.pairwise(ordered)]
    step = median(diffs)
    if step <= 0:
        return False
    tol = min(0.35, (0.25 * step)) if source is EvSource.EXIF else 0.25 * step

    return all(abs(diff - step) <= tol for diff in diffs)
