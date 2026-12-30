from photo_cull.clustering import (
    assign_groups,
    group_time_bursts,
    merge_bursts_by_phash,
)
from photo_cull.ingest import FileType, GroupBasis, ManifestEntry

THRESHOLD = 10
HASH_0 = "0000000000000000"


def bits_hash(count: int) -> str:
    return format((1 << count) - 1, "016x")


def phash_entry(
    name: str, capture_time: str | None, phash: str | None, exposure: float = 0.01
) -> ManifestEntry:
    return ManifestEntry(
        aperture=8.0,
        capture_time=capture_time,
        exposure_seconds=exposure,
        file_type=FileType.RAW,
        iso=100,
        path=name,
        subsec_seconds=None,
        make="SONY",
        phash=phash,
    )


def test_undated_frames_link_at_hamming_threshold() -> None:
    manifest = [
        phash_entry("undated_a.cr3", None, HASH_0),
        phash_entry("dated.cr3", "2024-01-01T09:00:00", bits_hash(30)),
        phash_entry("undated_b.cr3", None, bits_hash(10)),
    ]

    sets, bursts = group_time_bursts(manifest)
    assert bursts == [[0], [1], [2]]

    sets, phash_links = merge_bursts_by_phash(
        manifest, sets, bursts, hamming_threshold=THRESHOLD
    )

    assert phash_links == [(0, 2, 10)]
    assert sets.find(0) == sets.find(2)
    assert sets.find(0) != sets.find(1)
    assert assign_groups(manifest, sets, phash_links) == [[1], [0, 2]]
    assert manifest[0].group_basis is GroupBasis.PHASH
    assert manifest[2].group_basis is GroupBasis.PHASH
    assert manifest[0].group_id == manifest[2].group_id
    assert manifest[1].group_basis is None


def test_undated_frames_above_hamming_threshold_do_not_link() -> None:
    manifest = [
        phash_entry("undated_a.cr3", None, HASH_0),
        phash_entry("undated_b.cr3", None, bits_hash(11)),
    ]

    sets, bursts = group_time_bursts(manifest)
    sets, phash_links = merge_bursts_by_phash(
        manifest, sets, bursts, hamming_threshold=THRESHOLD
    )

    assert bursts == [[0], [1]]
    assert phash_links == []
    assert assign_groups(manifest, sets, phash_links) == [[0], [1]]
    assert [photo.group_basis for photo in manifest] == [None, None]


def test_undated_frames_missing_phash_do_not_link() -> None:
    manifest = [
        phash_entry("undated_a.cr3", None, HASH_0),
        phash_entry("undated_b.cr3", None, None),
    ]

    sets, bursts = group_time_bursts(manifest)
    sets, phash_links = merge_bursts_by_phash(
        manifest, sets, bursts, hamming_threshold=THRESHOLD
    )

    assert phash_links == []
    assert assign_groups(manifest, sets, phash_links) == [[0], [1]]
    assert [photo.group_basis for photo in manifest] == [None, None]


def test_phash_single_linkage_chains_groups_and_preserves_time_bursts() -> None:
    hash_a = HASH_0
    hash_b = bits_hash(8)
    hash_c = bits_hash(16)
    far_hash = "ffffffffffffffff"

    assert (int(hash_a, 16) ^ int(hash_b, 16)).bit_count() == 8
    assert (int(hash_b, 16) ^ int(hash_c, 16)).bit_count() == 8
    assert (int(hash_a, 16) ^ int(hash_c, 16)).bit_count() == 16 > THRESHOLD

    manifest = [
        phash_entry("a.arw", "2024-01-01T10:00:00", hash_a),
        phash_entry("b.arw", "2024-01-01T12:00:00", hash_b),
        phash_entry("c.arw", "2024-01-01T14:00:00", hash_c),
        phash_entry("d1.arw", "2024-01-01T20:00:00", far_hash),
        phash_entry("d2.arw", "2024-01-01T20:00:00.500000", far_hash),
    ]

    sets, time_bursts = group_time_bursts(manifest)
    assert time_bursts == [[0], [1], [2], [3, 4]]
    original_bursts = [list(burst) for burst in time_bursts]

    sets, phash_links = merge_bursts_by_phash(
        manifest, sets, time_bursts, hamming_threshold=THRESHOLD
    )

    assert phash_links == [(0, 1, 8), (1, 2, 8)]
    assert time_bursts == original_bursts == [[0], [1], [2], [3, 4]]

    groups = assign_groups(manifest, sets, phash_links)

    assert groups == [[0, 1, 2], [3, 4]]
    assert time_bursts == original_bursts == [[0], [1], [2], [3, 4]]
    assert [photo.group_basis for photo in manifest[:3]] == [GroupBasis.PHASH] * 3
    assert manifest[0].group_id == manifest[1].group_id == manifest[2].group_id
    assert [photo.group_basis for photo in manifest[3:]] == [GroupBasis.TIME] * 2
    assert manifest[3].group_id == manifest[4].group_id
    assert manifest[3].group_id != manifest[0].group_id
