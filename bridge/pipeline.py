"""Apply the same road-hazard rules to a live or recorded telemetry stream."""
from collections import OrderedDict

from transforms.aggregator.main import HazardTracker
from transforms.enrich import main as enrich
from transforms.tickets import main as tickets
from transforms.validate import main as validate
from transforms.warner import main as warner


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

        position = enrich.enrich(clean, self.history)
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
