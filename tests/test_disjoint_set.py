from photo_cull.clustering import DisjointSet


def chain_disjoint_set() -> DisjointSet:
    ds = DisjointSet(5)
    ds.parent = {0: 0, 1: 0, 2: 1, 3: 2, 4: 3}
    return ds


def two_sized_components() -> DisjointSet:
    ds = DisjointSet(6)
    ds.union(0, 1)
    ds.union(0, 2)
    ds.union(3, 4)
    return ds


def test_initialization_sets_self_parents_and_unit_sizes() -> None:
    ds = DisjointSet(4)

    assert ds.parent == {0: 0, 1: 1, 2: 2, 3: 3}
    assert ds.size == {0: 1, 1: 1, 2: 1, 3: 1}


def test_find_on_root_and_direct_child_returns_root() -> None:
    ds = chain_disjoint_set()
    before = dict(ds.parent)

    assert ds.find(0) == 0
    assert ds.find(1) == 0
    assert ds.parent == before


def test_find_path_halving_shortens_depth_without_full_flattening() -> None:
    ds = chain_disjoint_set()

    assert ds.find(4) == 0

    assert ds.parent == {0: 0, 1: 0, 2: 0, 3: 2, 4: 2}
    assert ds.parent[4] == 2
    assert ds.parent[2] == 0
    assert ds.parent[3] == 2


def test_find_repeated_calls_continue_compressing_to_root() -> None:
    ds = chain_disjoint_set()

    assert ds.find(4) == 0
    assert ds.find(4) == 0

    assert ds.parent[4] == 0
    assert ds.find(4) == 0


def test_find_preserves_partition_membership() -> None:
    ds = DisjointSet(6)
    ds.union(0, 1)
    ds.union(1, 2)
    ds.union(4, 5)

    roots = {i: ds.find(i) for i in range(6)}

    assert roots[0] == roots[1] == roots[2]
    assert roots[3] == 3
    assert roots[4] == roots[5]
    assert len({roots[0], roots[3], roots[4]}) == 3


def test_union_by_size_keeps_larger_root_for_either_argument_order() -> None:
    for a, b in ((2, 4), (4, 2)):
        ds = two_sized_components()

        ds.union(a, b)

        assert ds.find(0) == 0
        assert ds.find(2) == 0
        assert ds.find(3) == 0
        assert ds.find(4) == 0
        assert ds.parent[3] == 0
        assert ds.size[0] == 5
        assert ds.find(5) == 5
        assert ds.size[5] == 1


def test_union_equal_size_keeps_first_root_on_tie() -> None:
    ds = DisjointSet(4)
    ds.union(0, 1)
    ds.union(2, 3)

    ds.union(0, 2)

    assert ds.parent[2] == 0
    assert ds.size[0] == 4
    assert ds.subsets() == [[0, 1, 2, 3]]

    swapped = DisjointSet(4)
    swapped.union(0, 1)
    swapped.union(2, 3)

    swapped.union(2, 0)

    assert swapped.parent[0] == 2
    assert swapped.size[2] == 4
    assert swapped.subsets() == [[0, 1, 2, 3]]


def test_union_same_component_is_noop_without_inflating_size() -> None:
    ds = DisjointSet(5)
    ds.union(0, 1)
    ds.union(1, 2)
    before_parent = dict(ds.parent)
    before_size = dict(ds.size)

    ds.union(0, 2)
    ds.union(1, 1)

    assert ds.parent == before_parent
    assert ds.size == before_size
    assert ds.size[0] == 3
    assert ds.subsets() == [[0, 1, 2], [3], [4]]


def test_subsets_empty_and_initial_singletons() -> None:
    assert DisjointSet(0).subsets() == []
    assert DisjointSet(3).subsets() == [[0], [1], [2]]


def test_subsets_orders_groups_by_first_member_index() -> None:
    ds = DisjointSet(6)
    ds.union(4, 5)
    ds.union(1, 2)

    assert ds.subsets() == [[0], [1, 2], [3], [4, 5]]


def test_subsets_groups_by_root_not_direct_parent() -> None:
    ds = DisjointSet(5)
    ds.parent = {0: 0, 1: 0, 2: 3, 3: 4, 4: 0}

    assert ds.subsets() == [[0, 1, 2, 3, 4]]
