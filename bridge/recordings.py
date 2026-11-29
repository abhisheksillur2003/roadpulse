"""Read a local CSV recording and turn it into dashboard replay events."""
import csv
import io
import time
from datetime import datetime, timezone

from .transformation import Pipeline


MAX_BYTES = 1_048_576
MAX_ROWS = 10_000
MAX_EVENTS = 20_000
ANALYSIS_SECONDS = 15
MEASUREMENTS = ("lat", "lon", "speed_kmh", "heading_deg", "accel_z_g")
REQUIRED_COLUMNS = ("vehicle_id", "ts", *MEASUREMENTS)


def _record(row):
    vehicle_id = row["vehicle_id"]
    if not vehicle_id or len(vehicle_id) > 32:
        raise ValueError("vehicle_id must contain 1 to 32 characters")

    try:
        stamp = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError
        stamp = stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        raise ValueError("ts must be an ISO date and time with a timezone") from error

    record = {"vehicle_id": vehicle_id, "ts": stamp.isoformat()}
    for field in MEASUREMENTS:
        try:
            record[field] = float(row[field])
        except ValueError as error:
            raise ValueError(f"{field} must be a number") from error

    return stamp.timestamp(), record


def analyze(payload):
    deadline = time.monotonic() + ANALYSIS_SECONDS

    def check_deadline():
        if time.monotonic() >= deadline:
            raise ValueError("This recording takes too long to replay. Try a shorter drive.")

    try:
        source = io.StringIO(payload.decode("utf-8-sig"), newline="")
    except UnicodeDecodeError as error:
        raise ValueError("Save your recording as a UTF-8 CSV file.") from error

    rows, rejections = [], []
    skipped = 0

    def reject(line, reason):
        nonlocal skipped
        skipped += 1
        if len(rejections) < 5:
            rejections.append({"line": line, "reason": reason})

    reader = csv.reader(source, strict=True)
    try:
        columns = [value.strip().lower() for value in next(reader, [])]
        missing = [name for name in REQUIRED_COLUMNS if name not in columns]
        if missing:
            raise ValueError("Missing columns: " + ", ".join(missing))
        if len(set(columns)) != len(columns):
            raise ValueError("Column names must be unique.")

        for count, fields in enumerate(reader, 1):
            check_deadline()
            if count > MAX_ROWS:
                raise ValueError("Use a recording with up to 10,000 rows.")
            if not fields or not any(value.strip() for value in fields):
                continue
            line = reader.line_num
            if len(fields) != len(columns):
                reject(line, "wrong number of columns")
                continue
            try:
                stamp, record = _record(dict(zip(columns, (value.strip() for value in fields))))
                rows.append((stamp, line, record))
            except (ValueError, OverflowError, OSError) as error:
                reject(line, str(error))
    except csv.Error as error:
        raise ValueError(f"The CSV format is invalid near line {reader.line_num}.") from error

    events, paths = [], {}
    first_stamp = None
    current_stamp = 0.0

    def publish(kind, data):
        nonlocal first_stamp
        if len(events) >= MAX_EVENTS:
            raise ValueError("This recording creates too many map events. Try a shorter drive.")
        if first_stamp is None:
            first_stamp = current_stamp
        if kind == "position":
            paths.setdefault(data["vehicle_id"], []).append([data["lat"], data["lon"]])
        events.append({"offset": current_stamp - first_stamp, "type": kind, "data": data})

    pipeline = Pipeline(publish)
    now = time.time()
    accepted = 0
    for current_stamp, line, record in sorted(rows):
        check_deadline()
        reason = pipeline.process(record, now)
        if reason:
            reject(line, reason)
        else:
            accepted += 1

    check_deadline()
    if not accepted:
        detail = f' Line {rejections[0]["line"]}: {rejections[0]["reason"]}.' if rejections else ""
        raise ValueError("The file has no usable telemetry rows." + detail)

    return {"accepted": accepted, "skipped": skipped, "rejections": rejections,
            "duration": events[-1]["offset"], "events": events, "paths": list(paths.values())}
