"""RoadPulse generator: a simulated fleet driving Bengaluru routes.

Each car sends one telemetry message per tick to the raw topic. Driving over a hidden pothole at speed
gives a big vertical jolt; at a speed breaker the car brakes first, then jolts. All data is synthetic.

Config comes only from environment variables (see .env.example). Credentials are never logged.
Set DRY_RUN=1 to print messages instead of sending them (handy for testing on a laptop).
"""
import json
import logging
import math
import os
import random
import signal
import sys
import time
from datetime import datetime, timezone

log = logging.getLogger("generator")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


# ── config (environment only) ─────────────────────────────────────────
def env(name, default=None, cast=str):
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        log.error("Invalid value for %s; using default", name)
        return default


PREFIX = env("TEAM_PREFIX", "")
TOPIC = env("OUTPUT_TOPIC", f"{PREFIX}.telemetry.raw" if PREFIX else "")
N_CARS = max(1, min(env("N_CARS", 20, int), 200))
TICK_S = max(0.2, env("TICK_S", 1.0, float))
SEED = env("SEED", 42, int)
DRY_RUN = env("DRY_RUN", "0") == "1"
REPAIRED = {p.strip() for p in env("REPAIRED", "").split(",") if p.strip()}   # e.g. "P1,P3"
REPAIR_AFTER_S = env("DEMO_REPAIR_AFTER_S", 0.0, float)    # >0: P1 gets "repaired" after this many seconds
BAD_RATE = max(0.0, min(env("BAD_RECORD_RATE", 0.002, float), 0.2))   # occasional invalid records → DLQ demo
NOISE_SPIKE_RATE = env("NOISE_SPIKE_RATE", 0.0005, float)            # random one-off jolts ("could be anything")
ROUTES_FILE = env("ROUTES_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "routes.json"))


# ── geometry ──────────────────────────────────────────────────────────
def seg_len_m(a, b):
    dy = (b[0] - a[0]) * 110_540.0
    dx = (b[1] - a[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


class Route:
    def __init__(self, rid, pts):
        if len(pts) < 2:
            raise ValueError(f"route {rid} needs at least 2 points")
        self.id, self.pts = rid, [(float(p[0]), float(p[1])) for p in pts]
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
    routes = {rid: Route(rid, pts) for rid, pts in cfg["routes"].items()}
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
        self.id = f"KA01-{TYPES[i % len(TYPES)].upper()}-{i + 1:02d}"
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


def make_record(car, az, ax, rng):
    lat, lon, brg = car.route.locate(car.s)
    if car.dir < 0:
        brg = (brg + 180) % 360
    rec = {
        "vehicle_id": car.id, "type": car.kind,
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "lat": round(lat + rng.gauss(0, 0.00002), 6), "lon": round(lon + rng.gauss(0, 0.00002), 6),
        "speed_kmh": round(car.v * 3.6, 1), "heading_deg": round(brg, 1),
        "accel_z_g": round(az, 3), "accel_x_g": round(ax, 3),
    }
    if rng.random() < BAD_RATE:                          # deliberately broken record for the DLQ demo
        rec[rng.choice(["lat", "speed_kmh"])] = rng.choice([0.0, 999.0, None])
    return rec


# ── Kafka ─────────────────────────────────────────────────────────────
def make_producer():
    from confluent_kafka import Producer
    bootstrap = env("KAFKA_BOOTSTRAP")
    if not bootstrap:
        log.error("KAFKA_BOOTSTRAP is not set")
        sys.exit(2)
    conf = {
        "bootstrap.servers": bootstrap,
        "client.id": "roadpulse-generator",
        "acks": "all", "enable.idempotence": True,           # no duplicates on retry
        "linger.ms": 50, "compression.type": "lz4",          # small batches, less bandwidth
        "message.max.bytes": 100_000,
    }
    user = env("KAFKA_USERNAME")
    if user:
        conf.update({
            "security.protocol": env("KAFKA_SECURITY_PROTOCOL", "SASL_SSL"),
            "sasl.mechanisms": env("KAFKA_SASL_MECHANISM", "PLAIN"),
            "sasl.username": user, "sasl.password": env("KAFKA_PASSWORD", ""),
        })
    else:
        conf["security.protocol"] = env("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    return Producer(conf)


def main():
    if not TOPIC and not DRY_RUN:
        log.error("Set TEAM_PREFIX or OUTPUT_TOPIC")
        sys.exit(2)
    rng = random.Random(SEED)
    routes, potholes, breakers = load_world(ROUTES_FILE)
    rlist = list(routes.values())
    cars = [Car(i, rlist[i % len(rlist)], rng) for i in range(N_CARS)]
    producer = None if DRY_RUN else make_producer()
    failures = {"n": 0}

    def on_delivery(err, _msg):
        if err is not None:
            failures["n"] += 1

    stop = {"flag": False}
    def handle_stop(*_):
        stop["flag"] = True
    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    log.info("Generator started: %d cars, %d routes, %d potholes, %d speed breakers, topic=%s, dry_run=%s",
             len(cars), len(routes), len(potholes), len(breakers), TOPIC or "-", DRY_RUN)
    start, sent, last_log = time.monotonic(), 0, time.monotonic()
    next_tick = time.monotonic()
    while not stop["flag"]:
        repaired = set(REPAIRED)
        if REPAIR_AFTER_S > 0 and time.monotonic() - start > REPAIR_AFTER_S:
            repaired.add("P1")
        for car in cars:
            az, ax = car.step(TICK_S, potholes, breakers, repaired)
            rec = make_record(car, az, ax, rng)
            payload = json.dumps(rec, separators=(",", ":"))
            if DRY_RUN:
                if rec["accel_z_g"] is not None and rec["accel_z_g"] > 1.8:
                    print(payload, flush=True)
            else:
                try:
                    producer.produce(TOPIC, key=car.id, value=payload, on_delivery=on_delivery)
                except BufferError:
                    producer.poll(0.5)
                    producer.produce(TOPIC, key=car.id, value=payload, on_delivery=on_delivery)
            sent += 1
        if producer:
            producer.poll(0)
        if time.monotonic() - last_log > 30:
            log.info("sent=%d delivery_failures=%d repaired=%s", sent, failures["n"], sorted(repaired) or "-")
            last_log = time.monotonic()
        next_tick += TICK_S
        time.sleep(max(0.0, next_tick - time.monotonic()))

    if producer:
        left = producer.flush(10)
        log.info("Stopped. sent=%d unsent=%d", sent, left)


if __name__ == "__main__":
    main()
