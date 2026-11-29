"""Read RoadPulse results from the Condense-managed Kafka cluster."""
import asyncio
import json
import logging
import math
import os
import ssl

from transforms.common import num

log = logging.getLogger(__name__)

TOPICS = {
    "telemetry.enriched": "position",
    "hazards": "hazard",
    "alerts.vehicle": "alert",
    "tickets": "ticket",
}
EVENT_FIELDS = {
    "position": ("vehicle_id", "lat", "lon", "speed_kmh", "shock"),
    "hazard": ("cell", "lat", "lon", "status", "kind", "distinct_vehicles", "ts"),
    "alert": ("vehicle_id", "cell", "message", "distance_m", "ts"),
    "ticket": ("ticket_id", "cell", "action", "hits", "severity_rank", "ts"),
}
MAX_EVENT_BYTES = 65_536


def settings():
    broker = os.getenv("KAFKA_BOOTSTRAP", "").strip()
    prefix = os.getenv("TEAM_PREFIX", "").strip()
    if not broker or not prefix:
        raise ValueError("Set KAFKA_BOOTSTRAP and TEAM_PREFIX in .env.condense.")

    protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL").strip().upper()
    if protocol not in {"PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL"}:
        raise ValueError("Use the Kafka security protocol from your Condense workspace.")

    options = {"bootstrap_servers": broker, "security_protocol": protocol}
    if protocol.endswith("SSL"):
        options["ssl_context"] = ssl.create_default_context()
    if protocol.startswith("SASL_"):
        username = os.getenv("KAFKA_USERNAME")
        password = os.getenv("KAFKA_PASSWORD")
        if not username or not password:
            raise ValueError("Set KAFKA_USERNAME and KAFKA_PASSWORD in .env.condense.")
        options.update(sasl_mechanism=os.getenv("KAFKA_SASL_MECHANISM", "PLAIN").strip().upper(),
                       sasl_plain_username=username, sasl_plain_password=password)

    return {f"{prefix}.{name}": event for name, event in TOPICS.items()}, options


def decode_event(event, value):
    if value is None or len(value) > MAX_EVENT_BYTES:
        return None
    try:
        record = json.loads(value)
    except (ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None

    fields = EVENT_FIELDS[event]
    key = record.get(fields[0])
    if not isinstance(key, str) or not 1 <= len(key) <= 32:
        return None
    result = {}
    for field in fields:
        item = record.get(field)
        if isinstance(item, str):
            result[field] = item[:128]
        elif isinstance(item, float) and math.isfinite(item):
            result[field] = item
        elif isinstance(item, int) and abs(item) <= 2**53 - 1:
            result[field] = item
    if event in {"position", "hazard"}:
        if num(result.get("lat"), -90, 90) is None or num(result.get("lon"), -180, 180) is None:
            return None
    return result


async def run(topics, options, publish, set_status):
    from aiokafka import AIOKafkaConsumer
    from aiokafka.errors import KafkaError

    delay = 1
    while True:
        consumer = AIOKafkaConsumer(*topics, auto_offset_reset="latest", enable_auto_commit=False,
                                    max_partition_fetch_bytes=1_048_576, **options)
        try:
            await consumer.start()
            set_status("Condense connected", True)
            delay = 1
            async for message in consumer:
                event = topics.get(message.topic)
                if event is not None:
                    record = decode_event(event, message.value)
                    if record is not None:
                        publish(event, record)
        except (KafkaError, OSError) as error:
            log.warning("Condense connection failed (%s). Retrying in %s seconds.", type(error).__name__, delay)
            set_status("Condense connection retrying", False)
        finally:
            try:
                await consumer.stop()
            except (KafkaError, OSError):
                log.warning("Could not close the Condense consumer cleanly.")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)
