"""Stage 2 · Enrich: add the map cell (geohash), a shock flag, and whether the car braked just before.

telemetry.clean → telemetry.enriched (keyed by cell).
"""
from collections import OrderedDict, deque

from common import env, num, run, text, topic, ts_epoch

IN = topic("INPUT_TOPIC", "telemetry.clean")
OUT = topic("OUTPUT_TOPIC", "telemetry.enriched")
PRECISION = max(5, min(env("GEOHASH_PRECISION", 8, int), 9))     # 8 ≈ 38 m × 19 m
SHOCK_G = env("SHOCK_G", 0.8, float)                              # |accel_z − 1 g| above this = a jolt
MIN_SPEED = env("SHOCK_MIN_SPEED_KMH", 15.0, float)               # ignore jolts at walking pace
DECEL_RATIO = env("DECEL_RATIO", 0.75, float)                     # speed fell below 75% of the recent max
WINDOW_S = env("DECEL_WINDOW_S", 6.0, float)              # look back this many seconds for braking
MAX_VEHICLES = 20_000

_B32 = "0123456789bcdefghjkmnpqrstuvwxyz"
_hist = OrderedDict()   # vehicle_id → deque[(t, speed)]


def geohash(lat, lon, precision=PRECISION):
    lat_r, lon_r, out, bit, ch, even = [-90.0, 90.0], [-180.0, 180.0], [], 0, 0, True
    while len(out) < precision:
        rng, val = (lon_r, lon) if even else (lat_r, lat)
        mid = (rng[0] + rng[1]) / 2
        if val >= mid:
            ch, rng[0] = (ch << 1) | 1, mid
        else:
            ch, rng[1] = ch << 1, mid
        even, bit = not even, bit + 1
        if bit == 5:
            out.append(_B32[ch])
            bit, ch = 0, 0
    return "".join(out)


def handle(r, _src, _now):
    vid = text(r.get("vehicle_id"), 32)
    lat, lon = num(r.get("lat"), -90, 90), num(r.get("lon"), -180, 180)
    t = num(r.get("t")) or ts_epoch(r.get("ts"))          # "t" comes from validate; else parse ts
    speed, az = num(r.get("speed_kmh"), 0, 400), num(r.get("accel_z_g"), -10, 10)
    if not vid or None in (lat, lon, t, speed, az):
        return []
    h = _hist.get(vid)
    if h is None:
        h = _hist[vid] = deque(maxlen=16)
        if len(_hist) > MAX_VEHICLES:
            _hist.popitem(last=False)
    else:
        _hist.move_to_end(vid)
    prev_max = max((s for (ts, s) in h if t - ts <= WINDOW_S), default=None)
    h.append((t, speed))
    shock_g = abs(az - 1.0)
    out = dict(r)
    out.update({
        "cell": geohash(lat, lon),
        "shock": shock_g > SHOCK_G and speed > MIN_SPEED,
        "shock_g": round(shock_g, 3),
        "pre_event_decel": prev_max is not None and prev_max > 0 and speed < DECEL_RATIO * prev_max,
    })
    return [(OUT, out["cell"], out)]


if __name__ == "__main__":
    run("rp-enrich", [IN], handle)
