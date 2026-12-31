import itertools
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import correlation, median

from .constants import (
    CLOCK_JITTER_TOLERANCE_SECONDS,
    EXPOSURE_ROUNDING_TOLERANCE_RATIO,
)
from .ingest import BracketVerdict, EvSource, GroupBasis, ManifestEntry, ReviewReason

REVIEW_REASON_PRECEDENCE: tuple[ReviewReason, ...] = (
    ReviewReason.NEAR_BRACKET_2FRAME,
    ReviewReason.MOTION_BLUR,
    ReviewReason.BEHAVIOR_INCONCLUSIVE,
    ReviewReason.SHARPNESS_MARGIN,
)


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


@dataclass(frozen=True)
class GroupSummary:
    group_id: int
    basis: GroupBasis | None
    member_indices: tuple[int, ...]
    bracket_verdicts: tuple[BracketVerdict, ...]
    review_reasons: frozenset[ReviewReason]
    primary_review_reason: ReviewReason | None
    sharpness_margin: float | None


@dataclass(frozen=True)
class ClusterSummary:
    groups: tuple[GroupSummary, ...]
    phash_links: tuple[tuple[int, int, int], ...]


def cluster_manifest(
    manifest: list[ManifestEntry],
    *,
    burst_window_sec: float = 1.5,
    hamming_threshold: int = 10,
    exposure_bracket_min_photos: int = 3,
    sharpness_margin_threshold: float = 0.10,
) -> ClusterSummary:
    if not manifest:
        return ClusterSummary(groups=(), phash_links=())
    for entry in manifest:
        _reset_clustering_fields(entry)
    disjoint_groups, time_bursts = group_time_bursts(
        manifest,
        burst_window_sec=burst_window_sec,
        hamming_threshold=hamming_threshold,
    )
    for burst_indicies in time_bursts:
        burst_entries = [manifest[idx] for idx in burst_indicies]
        exposure_result, focus_result = (
            _classify_exposure_burst(
                burst_entries, min_photos=exposure_bracket_min_photos
            ),
            _classify_focus_burst(burst_entries),
        )
        verdict, burst_reasons = _combine_burst_classifications(
            exposure_result, focus_result
        )
        for burst_entry in burst_entries:
            burst_entry.bracket_verdict, burst_entry.review_reasons = (
                verdict,
                burst_reasons,
            )
    disjoint_groups, phash_links = merge_bursts_by_phash(
        manifest, disjoint_groups, time_bursts, hamming_threshold=hamming_threshold
    )
    sorted_groups = assign_groups(manifest, disjoint_groups, phash_links)
    group_summaries: list[GroupSummary] = []
    for group_id, member_indices in enumerate(sorted_groups):
        group_entries = [manifest[idx] for idx in member_indices]
        margin = _compute_sharpness_margin(group_entries)
        is_close_margin = margin is not None and margin <= sharpness_margin_threshold
        for g_entry in group_entries:
            if is_close_margin:
                g_entry.review_reasons = g_entry.review_reasons | {
                    ReviewReason.SHARPNESS_MARGIN
                }
            g_entry.review_reason = _select_primary_review_reason(
                g_entry.review_reasons
            )
        bracket_verdicts = tuple(
            dict.fromkeys(
                entry.bracket_verdict
                for entry in group_entries
                if entry.bracket_verdict is not None
            )
        )
        group_reasons = frozenset(
            reason for entry in group_entries for reason in entry.review_reasons
        )
        group_summaries.append(
            GroupSummary(
                group_id=group_id,
                basis=group_entries[0].group_basis,
                member_indices=tuple(member_indices),
                bracket_verdicts=bracket_verdicts,
                review_reasons=group_reasons,
                primary_review_reason=_select_primary_review_reason(group_reasons),
                sharpness_margin=margin,
            )
        )
    return ClusterSummary(
        groups=tuple(group_summaries),
        phash_links=tuple(phash_links),
    )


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


def _reset_clustering_fields(entry: ManifestEntry) -> None:
    entry.group_id = None
    entry.group_basis = None
    entry.bracket_verdict = None
    entry.review_reason = None
    entry.review_reasons = frozenset()


def _select_primary_review_reason(
    reasons: Iterable[ReviewReason],
) -> ReviewReason | None:
    reasons_set = set(reasons)
    for reason in REVIEW_REASON_PRECEDENCE:
        if reason in reasons_set:
            return reason
    return None


def _compute_sharpness_margin(entries: Sequence[ManifestEntry]) -> float | None:
    valid = [
        entry.sharpness
        for entry in entries
        if entry.sharpness is not None
        and math.isfinite(entry.sharpness)
        and entry.sharpness >= 0
    ]
    if len(valid) < 2:
        return None
    best, second = sorted(valid, reverse=True)[:2]
    if best <= 0:
        return None
    return (best - second) / best


def _combine_burst_classifications(
    exposure_result: tuple[BracketVerdict | None, ReviewReason | None],
    focus_result: tuple[BracketVerdict | None, ReviewReason | None],
) -> tuple[BracketVerdict | None, frozenset[ReviewReason]]:
    review_reasons: set[ReviewReason] = set()
    exposure_verdict, exposure_reason = exposure_result
    focus_verdict, focus_reason = focus_result
    if exposure_reason is not None:
        review_reasons.add(exposure_reason)
    if focus_reason is not None:
        review_reasons.add(focus_reason)
    if exposure_verdict is not None and focus_verdict is not None:
        return (None, frozenset(review_reasons | {ReviewReason.BEHAVIOR_INCONCLUSIVE}))
    verdict = exposure_verdict or focus_verdict
    if verdict is not None and review_reasons:
        return None, frozenset(review_reasons)
    return verdict, frozenset(review_reasons)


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
        has_distinct_ev = (
            ev_values is not None and max(ev_values) - min(ev_values) >= 0.3
        )
        if exif.any_exposure_exif or has_distinct_ev:
            return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
        return None, None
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


def _relative_setting(entry: ManifestEntry) -> float | None:
    """Return the log exposure setting without intermediate overflow."""
    exposure = (
        entry.actual_exposure_seconds
        if entry.actual_exposure_seconds is not None
        and math.isfinite(entry.actual_exposure_seconds)
        and entry.actual_exposure_seconds > 0
        else entry.exposure_seconds
    )
    iso = entry.iso
    aperture = entry.aperture
    if exposure is None or iso is None or aperture is None:
        return None
    if (
        not math.isfinite(exposure)
        or not math.isfinite(iso)
        or not math.isfinite(aperture)
        or exposure <= 0
        or iso <= 0
        or aperture <= 0
    ):
        return None
    return math.log2(exposure) + math.log2(iso) - 2 * math.log2(aperture)


def _has_constant_ev(settings: Sequence[float], tolerance: float) -> bool:
    """Check that a complete set of settings stays within tolerance."""
    return bool(settings) and max(settings) - min(settings) <= tolerance


def _is_approx_non_decreasing(values: Sequence[float], tolerance: float) -> bool:
    return all(b >= a - tolerance for a, b in itertools.pairwise(values))


def _is_approx_non_increasing(values: Sequence[float], tolerance: float) -> bool:
    return all(b <= a + tolerance for a, b in itertools.pairwise(values))


def _unimodal_peak_index(
    curve: Sequence[float],
    min_relative_prominence: float,
    monotonicity_tolerance: float = 0.03,
) -> int | None:
    """Find a unique, sufficiently prominent peak, including endpoints."""
    if len(curve) < 2:
        return None
    peak = max(curve)
    if peak <= 0 or curve.count(peak) != 1:
        return None
    index = curve.index(peak)
    step_tol = peak * monotonicity_tolerance
    if not _is_approx_non_decreasing(
        curve[: index + 1], step_tol
    ) or not _is_approx_non_increasing(curve[index:], step_tol):
        return None
    if index == 0:
        valley = min(curve[1:])
    elif index == len(curve) - 1:
        valley = min(curve[:-1])
    else:
        valley = max(min(curve[:index]), min(curve[index + 1 :]))
    return index if (peak - valley) / peak >= min_relative_prominence else None


def _anisotropy_ratio(horizontal: float, vertical: float) -> float:
    """Return unsigned directional strength relative to the weaker axis."""
    return max(horizontal, vertical) / max(min(horizontal, vertical), 1e-12)


def _tile_value(
    values: tuple[float, ...] | None, tile: int, *, exact: bool = False
) -> float | None:
    if values is None or (len(values) != 9 if exact else len(values) < 9):
        return None
    value = values[tile]
    if value is None or not math.isfinite(value) or value < 0:
        return None
    return value


def _focus_curves(
    entries: list[ManifestEntry], min_relative_prominence: float
) -> list[list[float]]:
    """Collect complete non-textureless tile curves."""
    curves: list[list[float]] = []
    for tile in range(9):
        values = [
            _tile_value(entry.tile_laplacian_variances, tile, exact=True)
            for entry in entries
        ]
        curve = [value for value in values if value is not None]
        if len(curve) != len(entries):
            continue
        peak = max(curve)
        if peak > 0 and (peak - min(curve)) / peak >= min_relative_prominence:
            curves.append(curve)
    return curves


def _has_directional_motion(
    entries: list[ManifestEntry],
    anisotropy_shift_factor: float,
    motion_sharpness_drop_ratio: float,
    min_motion_tiles: int,
) -> bool:
    """Compare each frame against same-tile directed ratio and sharpness medians."""
    counts = [0] * len(entries)
    for tile in range(9):
        observations: list[tuple[int, float, float]] = []
        for index, entry in enumerate(entries):
            horizontal = _tile_value(entry.tile_tenengrad_horiz_strengths, tile)
            vertical = _tile_value(entry.tile_tenengrad_vert_strengths, tile)
            lap = _tile_value(entry.tile_laplacian_variances, tile)
            if (
                horizontal is not None
                and vertical is not None
                and lap is not None
                and (horizontal > 0 or vertical > 0)
            ):
                directed_ratio = max(horizontal, 1e-12) / max(vertical, 1e-12)
                observations.append((index, directed_ratio, lap))
        if len(observations) < 3:
            continue
        baseline_ratio = median(ratio for _, ratio, _ in observations)
        baseline_lap = median(lap for _, _, lap in observations)
        for index, ratio, lap in observations:
            shift = max(
                ratio / max(baseline_ratio, 1e-12),
                baseline_ratio / max(ratio, 1e-12),
            )
            if (
                shift >= anisotropy_shift_factor
                and baseline_lap > 0
                and lap < baseline_lap
                and lap <= baseline_lap * (1.0 - motion_sharpness_drop_ratio)
            ):
                counts[index] += 1
                if counts[index] >= min_motion_tiles:
                    return True
    return False


def _classify_focus_burst(
    entries: list[ManifestEntry],
    *,
    min_photos: int = 3,
    constant_ev_tolerance: float = 0.3,
    preview_ev_tolerance: float = 0.5,
    min_informative_tiles: int = 3,
    tile_peak_relative_prominence: float = 0.10,
    monotonicity_tolerance: float = 0.03,
    anisotropy_shift_factor: float = 2.0,
    motion_sharpness_drop_ratio: float = 0.2,
    min_motion_tiles: int = 2,
) -> tuple[BracketVerdict | None, ReviewReason | None]:
    """Classify one original time burst without modifying its entries."""
    if len(entries) < 2:
        return None, None
    ordered = [entry for _, entry in sort_manifest(entries)]
    curves = _focus_curves(ordered, tile_peak_relative_prominence)
    peaks = [
        _unimodal_peak_index(
            curve, tile_peak_relative_prominence, monotonicity_tolerance
        )
        for curve in curves
    ]
    valid_peaks = [peak for peak in peaks if peak is not None]
    focus_flags = [
        bool(entry.bracket_exif and entry.bracket_exif.is_focus_bracket)
        for entry in ordered
    ]

    has_exclusion = any(
        entry.bracket_exif
        and (entry.bracket_exif.is_hdr_or_merged or entry.bracket_exif.is_wb_bracket)
        for entry in ordered
    ) or all(
        entry.bracket_exif and entry.bracket_exif.has_direct_exposure_bracket
        for entry in ordered
    )
    if has_exclusion:
        if any(focus_flags):
            return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
        return None, None

    if len(entries) == 2:
        if any(focus_flags) or len(set(valid_peaks)) >= 2:
            return None, ReviewReason.NEAR_BRACKET_2FRAME
        return None, None

    if any(focus_flags) and not all(focus_flags):
        return None, ReviewReason.BEHAVIOR_INCONCLUSIVE

    if _has_directional_motion(
        ordered, anisotropy_shift_factor, motion_sharpness_drop_ratio, min_motion_tiles
    ):
        return None, ReviewReason.MOTION_BLUR

    settings = [_relative_setting(entry) for entry in ordered]
    valid_settings = [setting for setting in settings if setting is not None]
    compensations = [
        entry.exposure_compensation
        for entry in ordered
        if entry.exposure_compensation is not None
        and math.isfinite(entry.exposure_compensation)
    ]
    estimated_evs = [
        entry.estimated_ev
        for entry in ordered
        if entry.estimated_ev is not None and math.isfinite(entry.estimated_ev)
    ]
    reliable_exposure = (
        len(valid_settings) == len(ordered)
        and _has_constant_ev(valid_settings, constant_ev_tolerance)
        and (
            len(compensations) != len(ordered)
            or _has_constant_ev(compensations, constant_ev_tolerance)
        )
        and (
            len(estimated_evs) != len(ordered)
            or _has_constant_ev(estimated_evs, preview_ev_tolerance)
        )
        and all(
            not (
                (entry.preview_near_black_fraction or 0.0) >= 0.50
                or (entry.preview_near_white_fraction or 0.0) >= 0.50
            )
            for entry in ordered
        )
    )
    if (
        len(ordered) >= min_photos
        and reliable_exposure
        and len(curves) >= min_informative_tiles
        and len(valid_peaks) == len(curves)
        and len(set(valid_peaks)) >= 2
    ):
        return BracketVerdict.FOCUS, None

    strong_non_unimodal = sum(
        1
        for curve, peak in zip(curves, peaks, strict=True)
        if peak is None and (max(curve) - min(curve)) / max(curve) >= 0.50
    )
    has_sweep_candidate = (
        len(valid_peaks) >= min_informative_tiles and len(set(valid_peaks)) >= 2
    )
    if (
        all(focus_flags)
        or has_sweep_candidate
        or strong_non_unimodal >= min_informative_tiles
    ):
        return None, ReviewReason.BEHAVIOR_INCONCLUSIVE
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
