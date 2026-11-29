"""Stage 4 · Proximity warner.

Reads hazards (to know where confirmed potholes are) and telemetry.enriched (where cars are going).
A car within WARN_M of a confirmed pothole and heading toward it (±HEADING_TOL°) gets one warning,
at most once per car per pothole every THROTTLE_S seconds. → alerts.vehicle (keyed by vehicle).
"""
import math

from common import env, num, run, text, topic, ts_epoch

HAZ = topic("HAZARDS_TOPIC", "hazards")
POS = topic("INPUT_TOPIC", "telemetry.enriched")
OUT = topic("OUTPUT_TOPIC", "alerts.vehicle")
WARN_M = env("WARN_M", 300.0, float)
MIN_M = env("MIN_M", 15.0, float)                     # already on top of it: too late to warn
HEADING_TOL = env("HEADING_TOL_DEG", 30.0, float)
THROTTLE_S = env("THROTTLE_S", 120.0, float)

active = {}      # hazard id → (lat, lon)   confirmed potholes only
last_warn = {}   # (vehicle_id, hazard id) → t


def dist_bearing(lat1, lon1, lat2, lon2):
    dy = (lat2 - lat1) * 110_540.0
    dx = (lon2 - lon1) * 111_320.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy), (math.degrees(math.atan2(dx, dy)) + 360) % 360


def on_hazard(r):
    hid = text(r.get("cell"), 32)
    lat, lon = num(r.get("lat"), -90, 90), num(r.get("lon"), -180, 180)
    if not hid or lat is None or lon is None:
        return
    if r.get("status") == "confirmed" and r.get("kind") == "pothole":
        active[hid] = (lat, lon)
    else:
        active.pop(hid, None)


def on_position(r, now):
    vid = text(r.get("vehicle_id"), 32)
    lat, lon = num(r.get("lat"), -90, 90), num(r.get("lon"), -180, 180)
    heading, speed = num(r.get("heading_deg"), 0, 360), num(r.get("speed_kmh"), 0, 400)
    if not vid or None in (lat, lon, heading, speed) or not active:
        return []
    t = num(r.get("t")) or ts_epoch(r.get("ts")) or now
    out = []
    for hid, (hlat, hlon) in active.items():
        d, brg = dist_bearing(lat, lon, hlat, hlon)
        if not (MIN_M < d <= WARN_M):
            continue
        if abs((brg - heading + 180) % 360 - 180) > HEADING_TOL:
            continue
        if t - last_warn.get((vid, hid), -1e18) < THROTTLE_S:
            continue
        last_warn[(vid, hid)] = t
        eta = round(d / max(speed / 3.6, 0.5))
        out.append((OUT, vid, {"vehicle_id": vid, "cell": hid, "distance_m": round(d), "eta_s": eta,
                               "message": f"Pothole ahead in {round(d / 10) * 10} m", "ts": t}))
    return out


def handle(r, src, now):
    if src == HAZ:
        on_hazard(r)
        return []
    return on_position(r, now)


def housekeeping(now):
    for k in [k for k, t in last_warn.items() if now - t > THROTTLE_S * 5]:
        del last_warn[k]
    return []


if __name__ == "__main__":
    run("rp-warner", [HAZ, POS], handle, every=housekeeping, every_s=60.0)
