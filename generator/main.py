"""Generate synthetic vehicle telemetry on routes across Karnataka."""
import json
import logging
import math
import random
from datetime import datetime, timezone
from pathlib import Path

from transforms.common import env

log = logging.getLogger(__name__)

TICK_S = 1.0
SEED = env("SEED", 42, int)
REPAIR_AFTER_S = env("SIMULATE_REPAIR_AFTER_S", 0.0, float)
BAD_RATE = 0.002
NOISE_SPIKE_RATE = 0.0005
ROUTES_FILE = Path(__file__).with_name("routes.json")


def seg_len_m(a, b):
    dy = (b[0] - a[0]) * 110_540.0
    dx = (b[1] - a[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


class Route:
    def __init__(self, rid, pts, name=None):
        if len(pts) < 2:
            raise ValueError(f"route {rid} needs at least 2 points")
        self.id, self.pts = rid, [(float(p[0]), float(p[1])) for p in pts]
        self.name = name or rid
        self.cum = [0.0]
        for a, b in zip(self.pts, self.pts[1:]):
            self.cum.append(self.cum[-1] + seg_len_m(a, b))
        self.length = self.cum[-1]

    def locate(self, s):
        """Position (lat, lon) and travel bearing (deg) at s metres from the start."""
        s = max(0.0, min(s, self.length))
        i = 1
        while i < len(self.cum) - 1 and self.cum[i] < s:
            i += 1
        a, b = self.pts[i - 1], self.pts[i]
        span = self.cum[i] - self.cum[i - 1] or 1.0
        k = (s - self.cum[i - 1]) / span
        lat, lon = a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k
        y = math.sin(math.radians(b[1] - a[1])) * math.cos(math.radians(b[0]))
        x = math.cos(math.radians(a[0])) * math.sin(math.radians(b[0])) - math.sin(math.radians(a[0])) * math.cos(math.radians(b[0])) * math.cos(math.radians(b[1] - a[1]))
        return lat, lon, (math.degrees(math.atan2(y, x)) + 360) % 360


def load_world(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    names = cfg.get("route_names", {})
    routes = {rid: Route(rid, pts, names.get(rid)) for rid, pts in cfg["routes"].items()}
    def hazards(key):
        out = []
        for h in cfg.get(key, []):
            r = routes.get(h["route"])
            if r and 0 <= float(h["at_m"]) <= r.length:
                out.append({"id": str(h["id"]), "route": r.id, "at_m": float(h["at_m"])})
            else:
                log.warning("Skipping %s %s: bad route or position", key, h.get("id"))
        return out
    return routes, hazards("potholes"), hazards("speed_breakers")


# ── the fleet ─────────────────────────────────────────────────────────
TYPES = ["car", "car", "car", "bus", "auto", "truck"]


class Car:
    def __init__(self, i, route, rng):
        self.id = f"KA-SIM-{TYPES[i % len(TYPES)].upper()}-{i + 1:03d}"
        self.kind = TYPES[i % len(TYPES)]
        self.route, self.rng = route, rng
        self.s = rng.uniform(0, route.length)
        self.dir = 1 if rng.random() < 0.5 else -1
        self.cruise = rng.uniform(28, 45) / 3.6          # m/s
        self.v = self.cruise

    def step(self, dt, potholes, breakers, repaired):
        """Advance one tick. Returns (accel_z_g, accel_x_g)."""
        rng = self.rng
        ahead = [b for b in breakers if b["route"] == self.route.id and 0 < (b["at_m"] - self.s) * self.dir < 35]
        target = 5.0 if ahead else self.cruise           # brake to ~18 km/h before a speed breaker
        v_old = self.v
        self.v += max(-2.5 * dt, min(1.2 * dt, target - self.v)) + rng.gauss(0, 0.15)
        self.v = max(2.0, min(self.v, 70 / 3.6))
        s_old = self.s
        self.s += self.dir * self.v * dt
        if self.s <= 0 or self.s >= self.route.length:   # turn around at the ends
            self.s = max(0.0, min(self.s, self.route.length))
            self.dir *= -1
        lo, hi = sorted((s_old, self.s))
        az = 1.0 + rng.gauss(0, 0.05)
        ax = (self.v - v_old) / dt / 9.81 + rng.gauss(0, 0.02)
        for p in potholes:
            if p["route"] == self.route.id and lo <= p["at_m"] <= hi and p["id"] not in repaired:
                az += rng.uniform(1.5, 2.4) * (1.0 if self.kind != "bus" else 0.7)
        for b in breakers:
            if b["route"] == self.route.id and lo <= b["at_m"] <= hi:
                az += rng.uniform(1.0, 1.4)
        if rng.random() < NOISE_SPIKE_RATE:
            az += rng.uniform(0.9, 1.3)
        return az, ax


def make_record(car, az, ax, rng, now):
    lat, lon, brg = car.route.locate(car.s)
    if car.dir < 0:
        brg = (brg + 180) % 360
    rec = {
        "vehicle_id": car.id, "type": car.kind,
        "ts": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "lat": round(lat + rng.gauss(0, 0.00002), 6), "lon": round(lon + rng.gauss(0, 0.00002), 6),
        "speed_kmh": round(car.v * 3.6, 1), "heading_deg": round(brg, 1),
        "accel_z_g": round(az, 3), "accel_x_g": round(ax, 3),
    }
    if rng.random() < BAD_RATE:                          # occasional invalid sensor reading
        rec[rng.choice(["lat", "speed_kmh"])] = rng.choice([0.0, 999.0, None])
    return rec


class Fleet:
    def __init__(self):
        self.rng = random.Random(SEED)
        routes, self.potholes, self.breakers = load_world(ROUTES_FILE)
        self.route_points = {name: route.pts for name, route in routes.items()}
        self.route_names = {name: route.name for name, route in routes.items()}
        paths = list(routes.values())
        fleet_size = max(1, min(env("N_CARS", 4 * len(paths), int), 200))
        self.cars = [Car(i, paths[i % len(paths)], self.rng) for i in range(fleet_size)]
        self.elapsed = 0.0

    def tick(self, now):
        self.elapsed += TICK_S
        repaired = {"P1"} if 0 < REPAIR_AFTER_S <= self.elapsed else set()
        for car in self.cars:
            az, ax = car.step(TICK_S, self.potholes, self.breakers, repaired)
            yield make_record(car, az, ax, self.rng, now)
