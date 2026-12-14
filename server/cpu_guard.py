"""Sustained high-CPU flag with hysteresis (pure maths, no Docker).

The z-score says "unusual compared with the last few minutes". If CPU stays
pinned, that becomes the new normal and the z-score fades. This flag says
"bad, and it is lasting", and stays true for as long as the problem does.

Rule, applied to the samples in order (oldest first):
- turn ON when CPU is >= TRIP_PCT for NEED_SAMPLES samples in a row;
- once on, stay on until CPU drops below CLEAR_PCT (hysteresis, so a value
  bouncing around 90% does not flip the flag on and off);
- a missing reading (app stopped) turns it off.
"""

TRIP_PCT = 90.0
CLEAR_PCT = 75.0
NEED_SAMPLES = 3


def cpu_state(values: list, interval_s: float, trip: float = TRIP_PCT,
              clear: float = CLEAR_PCT, need: int = NEED_SAMPLES) -> dict:
    """values: cpu_percent per sample, oldest first (None = no reading).

    Returns cpu_high, cpu_high_samples (length of the current high episode,
    counted from its first sample at or above `trip`) and cpu_high_for_s.
    """
    high = False
    streak = 0  # samples in a row >= trip while the flag is off
    episode = 0  # samples in the current episode while the flag is on
    for v in values:
        if v is None:
            high, streak, episode = False, 0, 0
        elif high:
            if v < clear:
                high, streak, episode = False, 0, 0
            else:
                episode += 1
        else:
            streak = streak + 1 if v >= trip else 0
            if streak >= need:
                high, episode = True, streak
    samples = episode if high else 0
    return {"cpu_high": high, "cpu_high_samples": samples,
            "cpu_high_for_s": round(samples * interval_s)}
