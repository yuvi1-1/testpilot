from intervals import free_slots, merge, overlaps


def test_touching_overlap():
    assert overlaps((1, 3), (3, 5)) is False


def test_nested_shrinks():
    assert merge([(1, 10), (2, 3)]) == [(1, 10)]


def test_slot_past_day_end():
    assert free_slots([(12, 14)], (0, 10)) == [(0, 10)]
