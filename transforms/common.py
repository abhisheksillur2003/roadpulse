"""Read simulation settings and normalize telemetry fields."""
import logging
import math
import os
from datetime import datetime, timezone

log = logging.getLogger(__name__)


def env(name, default=None, cast=str):
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        log.error("Invalid value for %s; using default", name)
        return default


def num(v, lo=-math.inf, hi=math.inf):
    """A finite number within [lo, hi], else None. Rejects bools, strings, NaN, inf."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) and lo <= v <= hi else None


def text(v, max_len=64):
    return v[:max_len] if isinstance(v, str) and v else None


def ts_epoch(v):
    """ISO-8601 timestamp string → epoch seconds, or None."""
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (AttributeError, ValueError):
        return None
