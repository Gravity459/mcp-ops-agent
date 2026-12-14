"""Sustained high-CPU flag: trip after 3 samples >= 90%, clear below 75%."""

from cpu_guard import cpu_state


def state(values):
    return cpu_state(values, interval_s=10)


def test_trips_after_three_high_samples_in_a_row():
    assert state([40, 95, 96])["cpu_high"] is False
    s = state([40, 95, 96, 97])
    assert s == {"cpu_high": True, "cpu_high_samples": 3, "cpu_high_for_s": 30}


def test_short_blip_never_trips():
    assert state([10, 99, 98, 20, 99, 10])["cpu_high"] is False


def test_hysteresis_stays_on_between_75_and_90():
    s = state([95, 96, 97, 92, 80, 76])
    assert s["cpu_high"] is True and s["cpu_high_samples"] == 6 and s["cpu_high_for_s"] == 60


def test_clears_below_75_and_needs_a_new_streak():
    assert state([95, 96, 97, 70])["cpu_high"] is False
    assert state([95, 96, 97, 70, 95, 95])["cpu_high"] is False
    assert state([95, 96, 97, 70, 95, 95, 95])["cpu_high_samples"] == 3


def test_bouncing_around_90_does_not_flip_once_on():
    s = state([91, 92, 93, 89, 91, 88, 90])
    assert s["cpu_high"] is True and s["cpu_high_samples"] == 7


def test_missing_reading_turns_it_off():
    assert state([95, 96, 97, None])["cpu_high"] is False


def test_exactly_at_the_lines():
    assert state([90, 90, 90])["cpu_high"] is True        # >= 90 trips
    assert state([90, 90, 90, 75])["cpu_high"] is True    # 75 is not below 75
    assert state([90, 90, 90, 74.9])["cpu_high"] is False


def test_empty_history():
    assert state([]) == {"cpu_high": False, "cpu_high_samples": 0, "cpu_high_for_s": 0}
