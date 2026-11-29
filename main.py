"""Stage 3 · Hazard aggregator (the brain).

telemetry.enriched → hazards (keyed by hazard id). For each spot it counts DIFFERENT vehicles that jolted nearby
in the last WINDOW_S seconds:
  1 vehicle            → suspected
  CONFIRM_N or more    → confirmed pothole
  mostly braked-before → speed breaker (never alerts)
A confirmed pothole loses confidence each time a vehicle drives over it smoothly; below RESOLVE_BELOW it is resolved.
Only changes are emitted, never one message per input.
"""
import math

from common import env, num, run, text, topic, ts_epoch

IN = topic("INPUT_TOPIC", "telemetry.enriched")
OUT = topic("OUTPUT_TOPIC", "hazards")
WINDOW_S = env("WINDOW_S", 600.0, float)              # 10 minutes
CONFIRM_N = max(2, env("CONFIRM_N", 3, int))          # distinct vehicles to confirm
MERGE_M = env("MERGE_M", 30.0, float)                 # jolts this close belong to the same hazard
PASS_M = env("PASS_M", 25.0, float)                   # "drove over it" radius for smooth passes
SMOOTH_MIN_KMH = env("SMOOTH_MIN_KMH", 25.0, float)
DECAY = env("DECAY", 0.15, float)                     # confidence lost per smooth pass
RESOLVE_BELOW = env("RESOLVE_BELOW", 0.3, float)
BREAKER_RATIO = env("BREAKER_RATIO", 0.6, float)      # share of braked-before hits that means "speed breaker"
TRAFFIC_S = 1800.0                                    # traffic counted over 30 minutes
MAX_HAZARDS, MAX_VEHICLES = 5_000, 20_000

hazards = {}     # id → state
vehicles = {}    # vehicle_id → {"near": {hazard_id: {"shock": bool, "speed": float}}, "seen": t}


def dist_m(lat1, lon1, lat2, lon2):
    dy = (lat2 - lat1) * 110_540.0
    dx = (lon2 - lon1) * 111_320.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def nearest(lat, lon, radius, active_only=False):
    best, best_d = None, radius
    for h in hazards.values():
        if active_only and h["status"] != "confirmed":
            continue
        d = dist_m(lat, lon, h["lat"], h["lon"])
        if d <= best_d:
            best, best_d = h, d
    return best


def snapshot(h, t):
    return {"cell": h["id"], "lat": round(h["lat"], 6), "lon": round(h["lon"], 6), "status": h["status"],
            "kind": h["kind"], "confidence": round(h["confidence"], 2), "distinct_vehicles": len(h["hits"]),
            "traffic_30m": len(h["traffic"]), "first_seen": h["first_seen"], "last_hit": h["last_hit"], "ts": t}


def classify(h):
    n = len(h["hits"])
    braked = sum(1 for (_, decel) in h["hits"].values() if decel)
    if n >= 2 and braked / n >= BREAKER_RATIO:
        return "speed_breaker", "confirmed"
    if h["status"] == "confirmed" and h["kind"] == "pothole":
        return "pothole", "confirmed"                    # stays confirmed until smooth passes resolve it
    return "pothole", ("confirmed" if n >= CONFIRM_N else "suspected")


def prune(h, t):
    h["hits"] = {v: x for v, x in h["hits"].items() if t - x[0] <= WINDOW_S}
    h["traffic"] = {v: ts for v, ts in h["traffic"].items() if t - ts <= TRAFFIC_S}


def on_shock(r, t, vid):
    h = nearest(r["lat"], r["lon"], MERGE_M)
    if h is None:
        if len(hazards) >= MAX_HAZARDS:
            return []
        h = {"id": r["cell"], "lat": r["lat"], "lon": r["lon"], "status": "suspected", "kind": "pothole",
             "confidence": 0.3, "hits": {}, "traffic": {}, "first_seen": t, "last_hit": t}
        if h["id"] in hazards:                           # same cell id re-used after an old hazard: make it unique
            h["id"] = f'{r["cell"]}-{int(t) % 100000}'
        hazards[h["id"]] = h
    elif h["status"] == "resolved":                      # jolts again after being fixed: start a fresh cycle
        h.update(status="suspected", kind="pothole", confidence=0.3, hits={}, first_seen=t)
    before = (h["status"], h["kind"], len(h["hits"]))
    prune(h, t)
    n = len(h["hits"])                                   # nudge the centre toward the new jolt
    h["lat"], h["lon"] = (h["lat"] * n + r["lat"]) / (n + 1), (h["lon"] * n + r["lon"]) / (n + 1)
    h["hits"][vid] = (t, bool(r.get("pre_event_decel")))
    h["traffic"][vid] = t
    h["last_hit"] = t
    h["kind"], h["status"] = classify(h)
    if h["status"] == "confirmed" and h["kind"] == "pothole":
        h["confidence"] = min(1.0, max(h["confidence"], 0.8) + (0.05 if before[0] == "confirmed" else 0))
    v = vehicles.setdefault(vid, {"near": {}, "seen": t})
    v["near"].setdefault(h["id"], {"shock": False, "speed": 0.0})["shock"] = True
    after = (h["status"], h["kind"], len(h["hits"]))
    return [(OUT, h["id"], snapshot(h, t))] if after != before else []


def track_passes(r, t, vid, speed):
    """Find vehicles that drove over a confirmed pothole without a jolt → lower its confidence."""
    out = []
    v = vehicles.get(vid)
    if v is None:
        if len(vehicles) >= MAX_VEHICLES:
            vehicles.pop(next(iter(vehicles)))
        v = vehicles[vid] = {"near": {}, "seen": t}
    v["seen"] = t
    for h in hazards.values():                            # entering a hazard zone
        if h["kind"] == "pothole" and h["status"] == "confirmed" and dist_m(r["lat"], r["lon"], h["lat"], h["lon"]) <= PASS_M:
            p = v["near"].setdefault(h["id"], {"shock": False, "speed": 0.0})
            p["speed"] = max(p["speed"], speed)
            h["traffic"][vid] = t
    for hid in list(v["near"]):                           # leaving a hazard zone → judge the pass
        h = hazards.get(hid)
        if h is None:
            del v["near"][hid]
            continue
        if dist_m(r["lat"], r["lon"], h["lat"], h["lon"]) > PASS_M * 1.6:
            p = v["near"].pop(hid)
            if not p["shock"] and p["speed"] >= SMOOTH_MIN_KMH and h["status"] == "confirmed" and h["kind"] == "pothole":
                h["confidence"] = max(0.0, h["confidence"] - DECAY)
                if h["confidence"] < RESOLVE_BELOW:
                    h["status"], h["hits"] = "resolved", {}
                out.append((OUT, h["id"], snapshot(h, t)))
    return out


def handle(r, _src, now):
    vid = text(r.get("vehicle_id"), 32)
    lat, lon = num(r.get("lat"), -90, 90), num(r.get("lon"), -180, 180)
    speed = num(r.get("speed_kmh"), 0, 400)
    t = num(r.get("t")) or ts_epoch(r.get("ts")) or now
    if not vid or None in (lat, lon, speed) or not text(r.get("cell"), 16):
        return []
    r = {**r, "lat": lat, "lon": lon}
    out = track_passes(r, t, vid, speed)
    if r.get("shock") is True:
        out += on_shock(r, t, vid)
    return out


def housekeeping(now):
    """Expire stale suspected hazards and forget idle vehicles, so memory never grows forever."""
    out = []
    for hid, h in list(hazards.items()):
        if h["status"] == "suspected" and now - h["last_hit"] > WINDOW_S:
            h["status"] = "resolved"
            out.append((OUT, hid, snapshot(h, now)))
            del hazards[hid]
        elif h["status"] == "resolved" and now - h["last_hit"] > 3 * WINDOW_S:
            del hazards[hid]
    for vid in [v for v, s in vehicles.items() if now - s["seen"] > 600]:
        del vehicles[vid]
    return out


if __name__ == "__main__":
    run("rp-aggregator", [IN], handle, every=housekeeping, every_s=30.0)
