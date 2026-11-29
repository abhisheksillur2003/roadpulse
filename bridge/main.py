"""Serve the RoadPulse dashboard and stream local simulation results."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect

from generator.main import Fleet
from . import recordings, simulation

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_CLIENTS = 20


class Dashboard:
    def __init__(self):
        self.fleet = Fleet()
        self.clients = set()
        self.positions = {}
        self.hazards = {}
        self.tickets = {}

    def publish(self, event, data):
        if event == "position":
            self.positions[data["vehicle_id"]] = data
        elif event == "hazard":
            self.hazards[data["cell"]] = data
        elif event == "ticket":
            self.tickets[data["ticket_id"]] = data

        message = {"type": event, "data": data}
        for queue in self.clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    def snapshot(self):
        return [
            {"type": event, "data": row}
            for event, rows in (
                ("position", self.positions.values()),
                ("hazard", self.hazards.values()),
                ("ticket", self.tickets.values()),
            )
            for row in rows
        ]


@asynccontextmanager
async def lifespan(app):
    dashboard = app.state.dashboard = Dashboard()
    async with asyncio.TaskGroup() as tasks:
        worker = tasks.create_task(simulation.run(dashboard.fleet, dashboard.publish))
        try:
            yield
        finally:
            worker.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/routes")
async def routes(include_names: bool = False):
    fleet = app.state.dashboard.fleet
    if include_names:
        return {key: {"name": fleet.route_names[key], "points": points} for key, points in fleet.route_points.items()}
    return fleet.route_points


def is_local_origin(connection):
    url = connection.url
    scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
    origin = url.replace(scheme=scheme, path="", query="")
    return origin.hostname in LOCAL_HOSTS and connection.headers.get("origin") == str(origin)


@app.post("/recordings/replay")
async def replay_recording(request: Request):
    if not is_local_origin(request):
        raise HTTPException(403, "Open the RoadPulse dashboard to replay a recording.")

    payload = bytearray()
    try:
        async for chunk in request.stream():
            if len(payload) + len(chunk) > recordings.MAX_BYTES:
                raise HTTPException(413, "Use a CSV file up to 1 MB.")
            payload.extend(chunk)
        return await asyncio.to_thread(recordings.analyze, bytes(payload))
    except ClientDisconnect as error:
        raise HTTPException(400, "The upload stopped before the file arrived.") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


async def read_until_disconnect(socket):
    while True:
        await socket.receive_text()


@app.websocket("/ws")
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


app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
