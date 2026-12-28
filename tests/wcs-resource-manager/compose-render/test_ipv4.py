import ipaddress

from wcs_resource_manager.ipv4 import IPv4Space


def space(pools, occupied=()):
    return IPv4Space(
        [ipaddress.IPv4Network(value) for value in pools],
        [ipaddress.IPv4Network(value) for value in occupied],
    )


def test_exact_hole_before_lower_larger_hole():
    allocator = space(["10.0.0.0/24", "10.0.1.0/29"])
    assert str(allocator.take(29)) == "10.0.1.0/29"
    assert str(allocator.take(24)) == "10.0.0.0/24"
    assert allocator.take(32) is None


def test_smallest_sufficient_hole_preserves_large_request():
    allocator = space(["10.0.0.0/24", "10.0.1.0/28"])
    assert str(allocator.take(29)) == "10.0.1.0/29"
    assert str(allocator.take(24)) == "10.0.0.0/24"
    assert str(allocator.take(29)) == "10.0.1.8/29"


def test_equal_holes_use_lowest_address_independent_of_input_order():
    allocator = space(["10.0.1.0/28", "10.0.0.0/28"])
    assert str(allocator.take(28)) == "10.0.0.0/28"
    assert str(allocator.take(28)) == "10.0.1.0/28"


def test_contiguous_holes_are_not_artificial_cidr_fragments():
    # Six consecutive host addresses form one hole, although CIDR summarization
    # represents them as /32, /31, /31, /32.
    allocator = space(["10.0.0.0/29"], ["10.0.0.0/32", "10.0.0.7/32"])
    assert str(allocator.take(32)) == "10.0.0.1/32"
    assert str(allocator.take(32)) == "10.0.0.2/32"


def test_unaligned_exact_size_hole_cannot_supply_a_cidr():
    allocator = space(
        ["10.0.0.0/27"],
        ["10.0.0.0/32", "10.0.0.9/32", "10.0.0.10/31", "10.0.0.12/30"],
    )
    # .1..8 is length eight but cannot hold an aligned /29.
    assert str(allocator.take(29)) == "10.0.0.16/29"
    assert str(allocator.take(29)) == "10.0.0.24/29"
    assert allocator.take(29) is None
    assert str(allocator.take(32)) == "10.0.0.1/32"


def test_alignment_leading_remainder_remains_available():
    allocator = space(["10.0.0.0/27"], ["10.0.0.0/32"])
    assert str(allocator.take(29)) == "10.0.0.8/29"
    assert str(allocator.take(32)) == "10.0.0.1/32"


def test_adjacent_pools_remain_separate():
    allocator = space(["10.0.0.0/29", "10.0.0.8/29"])
    assert allocator.take(28) is None
    assert str(allocator.take(29)) == "10.0.0.0/29"
    assert str(allocator.take(29)) == "10.0.0.8/29"


def test_fixed_placement_does_not_fall_back_to_another_hole():
    allocator = space(["10.0.0.0/24"], ["10.0.0.16/28"])
    assert allocator.take(29, required=ipaddress.IPv4Network("10.0.0.16/29")) is None
    selected = allocator.take(29, required=ipaddress.IPv4Network("10.0.0.40/29"))
    assert str(selected) == "10.0.0.40/29"
    assert str(allocator.take(29)) == "10.0.0.32/29"
    assert str(allocator.take(29)) == "10.0.0.0/29"


def test_overlapping_and_outside_occupied_ranges_are_clipped():
    allocator = space(
        ["10.0.0.0/24"],
        ["9.0.0.0/8", "10.0.0.0/26", "10.0.0.16/28", "11.0.0.0/8"],
    )
    assert str(allocator.take(26)) == "10.0.0.64/26"
    assert str(allocator.take(25)) == "10.0.0.128/25"
    assert allocator.take(32) is None


def test_sparse_large_pool_without_enumerating_addresses():
    allocator = space(["0.0.0.0/0"], ["255.255.255.254/32"])
    assert str(allocator.take(32)) == "255.255.255.255/32"
    assert str(allocator.take(1)) == "0.0.0.0/1"
