"""Validate telemetry values and filter duplicate reports."""
from generator.coverage import BOUNDS, contains
from transforms.common import env, num, text, ts_epoch

BOX = tuple(env(setting, limit, float) for setting, limit in zip(("LAT_MIN", "LAT_MAX", "LON_MIN", "LON_MAX"), BOUNDS))
MAX_SPEED = env("MAX_SPEED_KMH", 140.0, float)
FUTURE_S = env("MAX_FUTURE_S", 60.0, float)
SEEN_MAX = 50_000


def check(r, now, seen):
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
    if lat is None or lon is None or not contains(lat, lon):
        return None, "position outside Karnataka coverage"
    speed = num(r.get("speed_kmh"), 0, MAX_SPEED)
    if speed is None:
        return None, "bad speed"
    heading, az = num(r.get("heading_deg"), 0, 360), num(r.get("accel_z_g"), -5, 10)
    if heading is None or az is None:
        return None, "bad heading/accel"
    key = (vid, t)
    if key in seen:
        return None, "duplicate"
    seen[key] = None
    if len(seen) > SEEN_MAX:
        seen.popitem(last=False)
    return {"vehicle_id": vid, "type": text(r.get("type"), 16) or "car", "ts": ts, "t": t, "lat": lat, "lon": lon,
            "speed_kmh": speed, "heading_deg": heading, "accel_z_g": az,
            "accel_x_g": num(r.get("accel_x_g"), -5, 5) or 0.0}, None
