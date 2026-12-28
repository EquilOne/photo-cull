import itertools
from datetime import datetime, timedelta

from photo_cull.ingest import GroupBasis, ManifestEntry

from .constants import CLOCK_JITTER_TOL, EXPOSURE_ROUNDING_TOL


class DisjointSet:
    def __init__(self, n: int) -> None:
        self.parent: dict[int, int] = {i: i for i in range(n)}
        self.size: dict[int, int] = {i: 1 for i in range(n)}

    def find(self, x: int) -> int:
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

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


def _entry_sort_key(index: int, entry: ManifestEntry) -> tuple[bool, str, float, int]:
    return (
        entry.capture_time is None,
        entry.capture_time or "",
        entry.subsec if entry.subsec is not None else float("-inf"),
        index,
    )


def _hamming_hex(phash_a: str, phash_b: str) -> int:
    return (int(phash_a, 16) ^ int(phash_b, 16)).bit_count()


def _both_direct_bracket_exif(prev: ManifestEntry, curr: ManifestEntry) -> bool:
    if prev.bracket_exif is None or curr.bracket_exif is None:
        return False
    return (
        prev.bracket_exif.direct_exposure_bracket
        and curr.bracket_exif.direct_exposure_bracket
    )


def _capture_moment(entry: ManifestEntry) -> datetime | None:
    if entry.capture_time is None:
        return None
    return datetime.fromisoformat(entry.capture_time) + timedelta(
        seconds=entry.subsec or 0.0
    )


def _exposure_and_tol(entry: ManifestEntry) -> tuple[float, float]:
    if entry.exposure_actual is not None and entry.exposure_actual > 0:
        return entry.exposure_actual, CLOCK_JITTER_TOL
    if entry.exposure is not None and entry.exposure > 0:
        return entry.exposure, max(
            CLOCK_JITTER_TOL, EXPOSURE_ROUNDING_TOL * entry.exposure
        )
    return 0.0, 0.0


def _fits_idle_window(gap: float, exp: float, tol: float, burst_window: float) -> bool:
    if exp <= 0.0:
        return False
    idle = gap - exp
    return -tol <= idle <= burst_window + tol


def _is_long_exposure_cont(
    prev: ManifestEntry,
    curr: ManifestEntry,
    gap: float,
    burst_window: float,
    hamming_threshold: int,
) -> bool:
    prev_exp, prev_tol = _exposure_and_tol(prev)
    curr_exp, curr_tol = _exposure_and_tol(curr)

    timing_ok = _fits_idle_window(
        gap, prev_exp, prev_tol, burst_window
    ) or _fits_idle_window(gap, curr_exp, curr_tol, burst_window)
    if not timing_ok:
        return False

    if prev.phash is not None and curr.phash is not None:
        if _hamming_hex(prev.phash, curr.phash) <= hamming_threshold:
            return True
        return _both_direct_bracket_exif(prev, curr)
    return True


def sort_manifest(manifest: list[ManifestEntry]) -> list[tuple[int, ManifestEntry]]:
    return sorted(enumerate(manifest), key=lambda pair: _entry_sort_key(*pair))


def group_time_bursts(
    manifest: list[ManifestEntry],
    burst_window: float = 1.5,
    hamming_threshold: int = 10,
) -> tuple[DisjointSet, list[list[int]]]:
    ordered = sort_manifest(manifest)
    manifest_set = DisjointSet(len(manifest))
    moments = [_capture_moment(entry) for _, entry in ordered]
    for i in range(1, len(ordered)):
        prev_idx, prev_entry = ordered[i - 1]
        curr_idx, curr_entry = ordered[i]
        previous, current = moments[i - 1], moments[i]
        if current is None or previous is None:
            continue
        gap = (current - previous).total_seconds()
        if gap <= burst_window or _is_long_exposure_cont(
            prev_entry, curr_entry, gap, burst_window, hamming_threshold
        ):
            manifest_set.union(prev_idx, curr_idx)
    return manifest_set, manifest_set.subsets()


def link_phash(
    manifest: list[ManifestEntry],
    manifest_set: DisjointSet,
    time_bursts: list[list[int]],
    hamming_threshold: int = 10,
) -> tuple[DisjointSet, list[tuple[int, int, int]]]:
    phash_links: list[tuple[int, int, int]] = []
    for i in range(len(time_bursts)):
        for j in range(i + 1, len(time_bursts)):
            if manifest_set.find(time_bursts[i][0]) == manifest_set.find(
                time_bursts[j][0]
            ):
                continue
            for a, b in itertools.product(time_bursts[i], time_bursts[j]):
                hash_a, hash_b = manifest[a].phash, manifest[b].phash
                if hash_a is None or hash_b is None:
                    continue
                dist = _hamming_hex(hash_a, hash_b)
                if dist <= hamming_threshold:
                    manifest_set.union(a, b)
                    phash_links.append((a, b, dist))
                    break
    return manifest_set, phash_links


def assign_groups(
    manifest: list[ManifestEntry],
    manifest_set: DisjointSet,
    phash_links: list[tuple[int, int, int]],
) -> list[list[int]]:
    groups = manifest_set.subsets()

    def group_sort_key(group: list[int]) -> tuple[bool, str, float, int]:
        keys = []
        for idx in group:
            keys.append(_entry_sort_key(idx, manifest[idx]))
        return min(keys)

    sorted_groups = sorted(groups, key=group_sort_key)
    phash_roots: set[int] = {manifest_set.find(a) for a, _, _ in phash_links}
    for group_id, group in enumerate(sorted_groups):
        if manifest_set.find(group[0]) in phash_roots:
            basis = GroupBasis.PHASH
        elif len(group) > 1:
            basis = GroupBasis.TIME
        else:
            basis = None

        for idx in group:
            manifest[idx].group_id = group_id
            manifest[idx].group_basis = basis
    return sorted_groups
