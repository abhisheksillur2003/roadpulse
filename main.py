"""Stage 1 · Validate: good records → telemetry.clean, bad records → telemetry.dlq (with the reason).

Use this only if Condense's no-code conditional split can't express these checks.
"""
from collections import OrderedDict

from common import env, num, run, text, topic, ts_epoch

IN = topic("INPUT_TOPIC", "telemetry.raw")
OUT = topic("OUTPUT_TOPIC", "telemetry.clean")
DLQ = topic("DLQ_TOPIC", "telemetry.dlq")
BOX = (env("LAT_MIN", 12.7, float), env("LAT_MAX", 13.25, float), env("LON_MIN", 77.35, float), env("LON_MAX", 77.85, float))
MAX_SPEED = env("MAX_SPEED_KMH", 140.0, float)
FUTURE_S = env("MAX_FUTURE_S", 60.0, float)
_seen = OrderedDict()   # (vehicle_id, ts) → None, for de-duplication
SEEN_MAX = 50_000


def check(r, now):
    """Return (clean_record, None) or (None, reason)."""
    vid, ts = text(r.get("vehicle_id"), 32), text(r.get("ts"), 40)
    if not vid or not ts:
        return None, "missing vehicle_id/ts"
    t = ts_epoch(ts)
    if t is None:
        return None, "bad ts"
    if t > now + FUTURE_S:
        return None, "ts in future"
    lat, lon = num(r.get("lat"), BOX[0], BOX[1]), num(r.get("lon"), BOX[2], BOX[3])
    if lat is None or lon is None:
        return None, "position outside area"
    speed = num(r.get("speed_kmh"), 0, MAX_SPEED)
    if speed is None:
        return None, "bad speed"
    heading, az = num(r.get("heading_deg"), 0, 360), num(r.get("accel_z_g"), -5, 10)
    if heading is None or az is None:
        return None, "bad heading/accel"
    key = (vid, ts)
    if key in _seen:
        return None, "duplicate"
    _seen[key] = None
    if len(_seen) > SEEN_MAX:
        _seen.popitem(last=False)
    return {"vehicle_id": vid, "type": text(r.get("type"), 16) or "car", "ts": ts, "t": t, "lat": lat, "lon": lon,
            "speed_kmh": speed, "heading_deg": heading, "accel_z_g": az,
            "accel_x_g": num(r.get("accel_x_g"), -5, 5) or 0.0}, None


def handle(r, _src, now):
    clean, reason = check(r, now)
    if clean:
        return [(OUT, clean["vehicle_id"], clean)]
    preview = {k: r.get(k) for k in ("vehicle_id", "ts", "lat", "lon", "speed_kmh") if k in r}
    return [(DLQ, str(r.get("vehicle_id", ""))[:32] or None, {"reason": reason, "record": preview, "at": now})]


if __name__ == "__main__":
    run("rp-validate", [IN], handle)
