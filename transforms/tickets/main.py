"""Open, rank and close repair tickets as hazard estimates change."""

def handle(hazard, now, open_tickets):
    cell = hazard["cell"]
    active = hazard["kind"] == "pothole" and hazard["status"] == "confirmed"
    previous = open_tickets.get(cell)
    events = []

    if active:
        open_tickets[cell] = {
            "ticket_id": f"RP-{cell.upper()}",
            "cell": cell,
            "action": "open",
            "hits": hazard["distinct_vehicles"],
            "score": hazard["distinct_vehicles"] * max(1, hazard["traffic_30m"]),
            "severity_rank": previous["severity_rank"] if previous else None,
        }
    elif previous:
        del open_tickets[cell]
        events.append({**previous, "action": "close", "ts": now})
    else:
        return events

    ranked = sorted(open_tickets.values(), key=lambda ticket: (-ticket["score"], ticket["cell"]))
    for rank, ticket in enumerate(ranked, 1):
        hits_changed = ticket["cell"] == cell and previous and ticket["hits"] != previous["hits"]
        if ticket["severity_rank"] != rank or hits_changed:
            ticket["severity_rank"] = rank
            events.append({**ticket, "ts": now})
    return events
