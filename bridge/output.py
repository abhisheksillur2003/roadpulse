"""Cache dashboard events and stream them over the RoadPulse WebSocket."""
import asyncio

from fastapi import WebSocket, WebSocketDisconnect

from generator.ingestion import Fleet

LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_CLIENTS = 20


class Dashboard:
    def __init__(self):
        self.fleet = Fleet()
        self.clients = set()
        self.positions = {}
        self.hazards = {}
        self.tickets = {}
        self.source_status = {"message": "Simulation running", "connected": True}

    def set_source_status(self, message, connected):
        self.source_status = {"message": message, "connected": connected}
        self.publish("source", self.source_status)

    def publish(self, event, data):
        cache = None
        if event == "position":
            cache, key, limit = self.positions, data["vehicle_id"], 500
        elif event == "hazard":
            cache, key, limit = self.hazards, data["cell"], 5_000
        elif event == "ticket":
            cache, key, limit = self.tickets, data["ticket_id"], 2_000

        if cache is not None:
            cache.pop(key, None)
            cache[key] = data
            if len(cache) > limit:
                del cache[next(iter(cache))]

        message = {"type": event, "data": data}
        for queue in self.clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    def snapshot(self):
        return [{"type": "source", "data": self.source_status}] + [
            {"type": event, "data": row}
            for event, rows in (
                ("position", self.positions.values()),
                ("hazard", self.hazards.values()),
                ("ticket", self.tickets.values()),
            )
            for row in rows
        ]


def is_local_origin(connection):
    url = connection.url
    scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
    origin = url.replace(scheme=scheme, path="", query="")
    return origin.hostname in LOCAL_HOSTS and connection.headers.get("origin") == str(origin)


async def read_until_disconnect(socket):
    while True:
        await socket.receive_text()


async def dashboard_stream(socket: WebSocket):
    dashboard = socket.app.state.dashboard
    if not is_local_origin(socket) or len(dashboard.clients) >= MAX_CLIENTS:
        await socket.close(code=1008)
        return

    await socket.accept()
    queue = asyncio.Queue(maxsize=1000)
    snapshot = dashboard.snapshot()
    dashboard.clients.add(queue)
    reader = asyncio.create_task(read_until_disconnect(socket))
    pending = None
    try:
        for message in snapshot:
            await socket.send_json(message)
        while True:
            pending = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({pending, reader}, return_when=asyncio.FIRST_COMPLETED)
            if reader in done:
                reader.result()
                break
            await socket.send_json(pending.result())
    except WebSocketDisconnect:
        pass
    finally:
        dashboard.clients.discard(queue)
        reader.cancel()
        if pending is not None:
            pending.cancel()
        await asyncio.gather(reader, *([pending] if pending is not None else []), return_exceptions=True)
