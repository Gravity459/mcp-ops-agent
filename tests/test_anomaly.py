"""Unit tests for the rolling z-score detector and the sampler."""

import anomaly
from sampler import Sampler

STEADY_CPU = [10.0, 11.0, 9.0, 10.5, 9.5, 10.0, 11.0, 9.0, 10.0, 10.0]  # mean 10, std ~0.7


def sample(**metrics):
    base = {"app": "web", "status": "running"}
    return base | metrics


def history(n=12, **metrics):
    return [sample(**metrics) for _ in range(n)]


# --- score / check_metric ---------------------------------------------------

def test_spike_is_flagged_up():
    r = anomaly.check_metric("cpu_percent", 60.0, STEADY_CPU)
    assert r["anomaly"] is True and r["direction"] == "up"
    assert r["normal"] == 10.0 and r["z"] > 3


def test_normal_wobble_is_not_flagged():
    r = anomaly.check_metric("cpu_percent", 11.5, STEADY_CPU)
    assert r["anomaly"] is False and r["direction"] is None


def test_drop_is_flagged_down():
    hist = [500.0] * 12  # memory_mb steady at 500
    r = anomaly.check_metric("memory_mb", 300.0, hist)
    assert r["anomaly"] is True and r["direction"] == "down"


def test_flat_history_uses_std_floor():
    # std is 0 here; without a floor any change would be "infinite".
    flat = [0.0] * 12
    small = anomaly.check_metric("error_rate", 0.01, flat)   # 1% errors: z = 0.5
    big = anomaly.check_metric("error_rate", 0.5, flat)      # 50% errors: z = 25
    assert small["anomaly"] is False
    assert big["anomaly"] is True and big["z"] == 25.0


def test_warming_up_until_enough_samples():
    r = anomaly.check_metric("cpu_percent", 99.0, STEADY_CPU[:5])
    assert r == {"status": "warming_up", "value": 99.0, "samples": 5, "needed": 10,
                 "anomaly": False}


def test_missing_reading_after_steady_history_is_flagged():
    r = anomaly.check_metric("response_ms", None, [30.0] * 12)
    assert r["anomaly"] is True and r["direction"] == "missing"


def test_none_values_in_history_are_skipped():
    hist = [None] * 5 + STEADY_CPU  # 10 real readings remain
    r = anomaly.check_metric("cpu_percent", 10.0, hist)
    assert r["status"] == "checked" and r["anomaly"] is False


def test_threshold_is_configurable():
    r = anomaly.check_metric("cpu_percent", 12.0, STEADY_CPU, threshold=2.0)
    assert r["anomaly"] is True  # z ~2.8: flagged at 2.0, not at 3.0


# --- detect -----------------------------------------------------------------

def test_detect_db_down_story():
    hist = history(cpu_percent=1.0, memory_mb=40.0, response_ms=35.0, error_rate=0.0)
    now = sample(cpu_percent=1.2, memory_mb=41.0, response_ms=38.0, error_rate=0.6)
    out = anomaly.detect(now, hist)
    assert out["anomalies"] == ["error_rate"]
    assert out["metrics"]["error_rate"]["direction"] == "up"
    assert out["samples"] == 12


def test_detect_skips_metrics_the_app_never_has():
    hist = history(cpu_percent=3.0, memory_mb=400.0, response_ms=None, error_rate=None)
    now = sample(cpu_percent=3.0, memory_mb=401.0, response_ms=None, error_rate=None)
    out = anomaly.detect(now, hist)
    assert set(out["metrics"]) == {"cpu_percent", "memory_mb"}
    assert out["anomalies"] == []


def test_detect_stopped_app_flags_missing_metrics():
    hist = history(cpu_percent=3.0, memory_mb=400.0)
    now = {"app": "db", "status": "exited", "cpu_percent": None, "memory_mb": None}
    out = anomaly.detect(now, hist)
    assert out["status"] == "exited"
    assert out["anomalies"] == ["cpu_percent", "memory_mb"]


# --- sampler ----------------------------------------------------------------

def test_sampler_keeps_only_last_maxlen_samples():
    n = iter(range(100))
    s = Sampler(lambda: {"web": {"cpu_percent": next(n)}}, maxlen=3)
    for _ in range(5):
        s.tick()
    assert [h["cpu_percent"] for h in s.history("web")] == [2, 3, 4]


def test_sampler_survives_collect_errors():
    def boom():
        raise RuntimeError("docker down")
    s = Sampler(boom)
    s.tick()  # must not raise
    assert s.history("web") == []


def test_sampler_thread_starts_and_stops():
    s = Sampler(lambda: {"web": {"cpu_percent": 1.0}}, interval=0.01)
    s.start()
    import time
    time.sleep(0.1)
    s.stop()
    assert len(s.history("web")) >= 2
