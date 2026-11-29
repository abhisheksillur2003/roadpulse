"""Enrich telemetry and apply road-hazard rules for live and recorded drives."""
from collections import OrderedDict, deque

from transforms.aggregator.main import HazardTracker
from transforms.common import env, num, text, ts_epoch
from transforms.tickets import main as tickets
from transforms.validate import validation as validate
from transforms.warner import main as warner


PRECISION = max(5, min(env("GEOHASH_PRECISION", 8, int), 9))     # 8 ≈ 38 m × 19 m
SHOCK_G = env("SHOCK_G", 0.8, float)                              # |accel_z − 1 g| above this = a jolt
MIN_SPEED = env("SHOCK_MIN_SPEED_KMH", 15.0, float)               # ignore jolts at walking pace
DECEL_RATIO = env("DECEL_RATIO", 0.75, float)                     # speed fell below 75% of the recent max
WINDOW_S = env("DECEL_WINDOW_S", 6.0, float)              # look back this many seconds for braking
MAX_VEHICLES = 20_000

_B32 = "0123456789bcdefghjkmnpqrstuvwxyz"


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


def enrich(r, history):
    """Add the map cell, jolt flag, and braking flag to a reading."""
    vid = text(r.get("vehicle_id"), 32)
    lat, lon = num(r.get("lat"), -90, 90), num(r.get("lon"), -180, 180)
    t = num(r.get("t")) or ts_epoch(r.get("ts"))          # "t" comes from validate; else parse ts
    speed, az = num(r.get("speed_kmh"), 0, 400), num(r.get("accel_z_g"), -10, 10)
    if not vid or None in (lat, lon, t, speed, az):
        return None
    h = history.get(vid)
    if h is None:
        h = history[vid] = deque(maxlen=16)
        if len(history) > MAX_VEHICLES:
            history.popitem(last=False)
    else:
        history.move_to_end(vid)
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
    return out


class Pipeline:
    def __init__(self, publish):
        self.publish = publish
        self.seen = OrderedDict()
        self.history = OrderedDict()
        self.tracker = HazardTracker()
        self.active_hazards = {}
        self.last_warnings = {}
        self.open_tickets = {}
        self.next_cleanup = None

    def publish_hazards(self, hazards, now):
        for hazard in hazards:
            warner.on_hazard(hazard, self.active_hazards)
            self.publish("hazard", hazard)
            for ticket in tickets.handle(hazard, now, self.open_tickets):
                self.publish("ticket", ticket)

    def process(self, record, now):
        clean, reason = validate.check(record, now, self.seen)
        if clean is None:
            return reason

        position = enrich(clean, self.history)
        if position is None:
            return "invalid telemetry"

        stamp = position["t"]
        if self.next_cleanup is None or stamp >= self.next_cleanup:
            self.publish_hazards(self.tracker.housekeeping(stamp), stamp)
            warner.housekeeping(stamp, self.last_warnings)
            self.next_cleanup = stamp + 30

        self.publish("position", {field: position[field] for field in ("vehicle_id", "lat", "lon", "speed_kmh", "shock")})
        self.publish_hazards(self.tracker.handle(position, stamp), stamp)
        for alert in warner.on_position(position, stamp, self.active_hazards, self.last_warnings):
            self.publish("alert", alert)
        return None
