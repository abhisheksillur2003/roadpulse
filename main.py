"""Stage 5 · Ticket router.

hazards → tickets. A pothole that becomes confirmed opens a repair ticket; when it is resolved the ticket closes.
Severity rank: open tickets ordered by (distinct vehicles × traffic in the last 30 min), 1 = fix first.
Use this only if Condense's prebuilt Alerts / conditional split can't express it.
"""
from common import num, run, text, topic

IN = topic("INPUT_TOPIC", "hazards")
OUT = topic("OUTPUT_TOPIC", "tickets")

open_tickets = {}   # hazard id → {"ticket_id", "score", "hits"}


def rank_of(hid):
    order = sorted(open_tickets, key=lambda k: -open_tickets[k]["score"])
    return order.index(hid) + 1


def handle(r, _src, now):
    hid, status = text(r.get("cell"), 32), r.get("status")
    if not hid:
        return []
    if r.get("kind") != "pothole":                       # turned out to be a speed breaker: close any ticket
        if hid in open_tickets:
            t = open_tickets.pop(hid)
            return [(OUT, hid, {"ticket_id": t["ticket_id"], "cell": hid, "action": "close", "hits": t["hits"],
                                "reason": "speed breaker", "ts": now})]
        return []
    hits = int(num(r.get("distinct_vehicles"), 0, 10_000) or 0)
    traffic = int(num(r.get("traffic_30m"), 0, 100_000) or 0)
    tid = f"RP-{hid.upper()}"
    if status == "confirmed":
        is_new = hid not in open_tickets
        open_tickets[hid] = {"ticket_id": tid, "score": hits * max(1, traffic), "hits": hits}
        if not is_new:
            return []
        return [(OUT, hid, {"ticket_id": tid, "cell": hid, "action": "open", "hits": hits,
                            "severity_rank": rank_of(hid), "lat": r.get("lat"), "lon": r.get("lon"), "ts": now})]
    if status == "resolved" and hid in open_tickets:
        t = open_tickets.pop(hid)
        return [(OUT, hid, {"ticket_id": t["ticket_id"], "cell": hid, "action": "close", "hits": t["hits"], "ts": now})]
    return []


if __name__ == "__main__":
    run("rp-tickets", [IN], handle)
