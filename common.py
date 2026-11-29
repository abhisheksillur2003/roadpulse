"""Shared helpers for every RoadPulse Condense app: env config, Kafka clients, safe JSON parsing, run loop.

Copy this same file into each app. Config comes only from environment variables; credentials are never logged.
"""
import json
import logging
import math
import os
import signal
import sys
import time

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("roadpulse")

MAX_MSG_BYTES = 64 * 1024          # ignore anything bigger: protects memory and CPU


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


def topic(env_name, suffix):
    """Topic name from its ENV, else <TEAM_PREFIX>.<suffix>."""
    return env(env_name) or (f"{PREFIX}.{suffix}" if PREFIX else suffix)


def num(v, lo=-math.inf, hi=math.inf):
    """A finite number within [lo, hi], else None. Rejects bools, strings, NaN, inf."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) and lo <= v <= hi else None


def text(v, max_len=64):
    return v[:max_len] if isinstance(v, str) and v else None


def parse(value):
    """Bytes → dict, or None if too big / not JSON / not an object."""
    if value is None or len(value) > MAX_MSG_BYTES:
        return None
    try:
        obj = json.loads(value)
    except (ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def ts_epoch(v):
    """ISO-8601 timestamp string → epoch seconds, or None."""
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (AttributeError, ValueError):
        return None


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False)


# ── Kafka clients ─────────────────────────────────────────────────────
def _security():
    conf = {}
    user = env("KAFKA_USERNAME")
    if user:
        conf.update({
            "security.protocol": env("KAFKA_SECURITY_PROTOCOL", "SASL_SSL"),
            "sasl.mechanisms": env("KAFKA_SASL_MECHANISM", "PLAIN"),
            "sasl.username": user,
            "sasl.password": env("KAFKA_PASSWORD", ""),
        })
    else:
        conf["security.protocol"] = env("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    return conf


def _bootstrap():
    b = env("KAFKA_BOOTSTRAP")
    if not b:
        log.error("KAFKA_BOOTSTRAP is not set")
        sys.exit(2)
    return b


def make_producer(client_id):
    from confluent_kafka import Producer
    return Producer({
        "bootstrap.servers": _bootstrap(), "client.id": client_id,
        "acks": "all", "enable.idempotence": True,
        "linger.ms": 20, "compression.type": "lz4", "message.max.bytes": MAX_MSG_BYTES * 2,
        **_security(),
    })


def make_consumer(app, topics):
    from confluent_kafka import Consumer
    group = env("GROUP_ID", f"{PREFIX}.{app}" if PREFIX else app)    # groups must also carry the team prefix
    c = Consumer({
        "bootstrap.servers": _bootstrap(), "client.id": app, "group.id": group,
        "auto.offset.reset": env("OFFSET_RESET", "latest"),          # live demo: start from now, not old backlog
        "enable.auto.commit": True, "enable.auto.offset.store": False,  # commit only what we finished
        "max.partition.fetch.bytes": 1_048_576,
        **_security(),
    })
    c.subscribe(topics)
    return c


def run(app, in_topics, handler, every=None, every_s=30.0):
    """Consume in_topics, call handler(record, source_topic, now) → [(topic, key, dict), ...], produce results.

    every(now) → [(topic, key, dict), ...] is an optional housekeeping hook called every every_s seconds.
    At-least-once: offsets are stored only after the outputs were handed to the producer.
    """
    consumer, producer = make_consumer(app, in_topics), make_producer(app)
    stats = {"in": 0, "out": 0, "bad": 0, "fail": 0}

    def delivered(err, _msg):
        if err is not None:
            stats["fail"] += 1

    def emit(outs):
        for t, key, obj in outs or ():
            try:
                producer.produce(t, key=key, value=dumps(obj), on_delivery=delivered)
            except BufferError:
                producer.poll(0.5)
                producer.produce(t, key=key, value=dumps(obj), on_delivery=delivered)
            except (ValueError, TypeError):
                stats["bad"] += 1
            stats["out"] += 1

    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    log.info("%s started: in=%s", app, ",".join(in_topics))
    last_stats = last_every = time.monotonic()
    try:
        while not stop["flag"]:
            msg = consumer.poll(1.0)
            now = time.time()
            if msg is not None:
                if msg.error():
                    log.warning("Kafka error: %s", msg.error())
                else:
                    stats["in"] += 1
                    rec = parse(msg.value())
                    if rec is None:
                        stats["bad"] += 1
                    else:
                        try:
                            emit(handler(rec, msg.topic(), now))
                        except Exception:                       # one bad record must never stop the stream
                            stats["bad"] += 1
                            log.exception("Handler failed; record skipped")
                    consumer.store_offsets(msg)
            producer.poll(0)
            if every and time.monotonic() - last_every >= every_s:
                emit(every(now))
                last_every = time.monotonic()
            if time.monotonic() - last_stats >= 30:
                log.info("stats %s", stats)
                last_stats = time.monotonic()
    finally:
        producer.flush(10)
        consumer.close()
        log.info("%s stopped %s", app, stats)
