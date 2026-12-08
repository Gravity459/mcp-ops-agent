"""Rolling z-score anomaly detection (pure maths, no Docker).

z = (value - mean) / std, where mean and std come from the app's recent
history. |z| >= THRESHOLD means the value is far from "normal" for this app.
"""

from statistics import fmean, pstdev

METRICS = ("cpu_percent", "memory_mb", "response_ms", "error_rate")
THRESHOLD = 3.0
MIN_SAMPLES = 10  # below this we do not judge: "warming up"

# Smallest wobble we accept per metric. A perfectly flat history has std 0,
# which would make any tiny change look infinite. These floors stop that.
STD_FLOOR = {
    "cpu_percent": 1.0,   # percentage points
    "memory_mb": 5.0,     # MB
    "response_ms": 10.0,  # ms
    "error_rate": 0.02,   # 2 percentage points of requests
}


def score(value: float, history: list[float], floor: float) -> tuple[float, float]:
    """Return (mean, z) of `value` against `history`, with a minimum std."""
    mean = fmean(history)
    std = max(pstdev(history), floor)
    return mean, (value - mean) / std


def check_metric(name: str, value, history: list, threshold: float = THRESHOLD,
                 min_samples: int = MIN_SAMPLES) -> dict:
    """Judge one metric. History may contain None (no reading); those are skipped."""
    past = [v for v in history if v is not None]
    if len(past) < min_samples:
        return {"status": "warming_up", "value": value, "samples": len(past),
                "needed": min_samples, "anomaly": False}

    if value is None:
        # We had steady readings and now get nothing: the app or site stopped answering.
        return {"status": "checked", "value": None, "normal": round(fmean(past), 3),
                "z": None, "anomaly": True, "direction": "missing"}

    mean, z = score(value, past, STD_FLOOR[name])
    anomalous = abs(z) >= threshold
    return {
        "status": "checked",
        "value": value,
        "normal": round(mean, 3),
        "z": round(z, 2),
        "anomaly": anomalous,
        "direction": ("up" if z > 0 else "down") if anomalous else None,
    }


def detect(current: dict, history: list[dict], threshold: float = THRESHOLD,
           min_samples: int = MIN_SAMPLES) -> dict:
    """Compare one fresh metrics sample with past samples for the same app.

    Metrics the app never reports (e.g. response_ms for MySQL) are skipped.
    """
    results = {}
    for name in METRICS:
        past = [h.get(name) for h in history]
        if current.get(name) is None and all(v is None for v in past):
            continue  # this app does not have this metric at all
        results[name] = check_metric(name, current.get(name), past, threshold, min_samples)

    return {
        "app": current.get("app"),
        "status": current.get("status"),
        "samples": len(history),
        "anomalies": [n for n, r in results.items() if r["anomaly"]],
        "metrics": results,
    }
