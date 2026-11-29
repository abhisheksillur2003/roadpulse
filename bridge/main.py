"""Configure the RoadPulse application, routes, and live data source."""
import asyncio
import os
from contextlib import asynccontextmanager
from importlib.util import find_spec
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect

from . import condense, recordings, simulation
from .output import Dashboard, dashboard_stream, is_local_origin

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
REPLAY_UPLOAD_SECONDS = 10


@asynccontextmanager
async def lifespan(app):
    dashboard = app.state.dashboard = Dashboard()
    app.state.replay_lock = asyncio.Lock()
    source = os.getenv("ROADPULSE_SOURCE", "simulation")
    if source == "condense":
        if find_spec("aiokafka") is None:
            raise RuntimeError("Install requirements-condense.txt to use Condense mode.")
        topics, options = condense.settings()
        dashboard.set_source_status("Connecting to Condense", False)
        stream = condense.run(topics, options, dashboard.publish, dashboard.set_source_status)
    elif source == "simulation":
        stream = simulation.run(dashboard.fleet, dashboard.publish)
    else:
        raise ValueError("ROADPULSE_SOURCE must be simulation or condense.")
    async with asyncio.TaskGroup() as tasks:
        worker = tasks.create_task(stream)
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


async def read_replay_upload(request):
    payload = bytearray()
    try:
        async with asyncio.timeout(REPLAY_UPLOAD_SECONDS):
            async for chunk in request.stream():
                if len(payload) + len(chunk) > recordings.MAX_BYTES:
                    raise HTTPException(413, "Use a CSV file up to 1 MB.")
                payload.extend(chunk)
    except TimeoutError as error:
        raise HTTPException(408, "The CSV upload timed out. Try again.") from error
    except ClientDisconnect as error:
        raise HTTPException(400, "The upload stopped before the file arrived.") from error
    return bytes(payload)


@app.post("/recordings/replay")
async def replay_recording(request: Request):
    if not is_local_origin(request):
        raise HTTPException(403, "Open the RoadPulse dashboard to replay a recording.")

    lock = request.app.state.replay_lock
    if lock.locked():
        raise HTTPException(429, "RoadPulse is already reading a recording. Try again shortly.")

    async with lock:
        payload = await read_replay_upload(request)
        worker = asyncio.create_task(asyncio.to_thread(recordings.analyze, payload))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Keep the slot until the bounded work in the thread actually ends.
            await asyncio.gather(worker, return_exceptions=True)
            raise
        except ValueError as error:
            raise HTTPException(422, str(error)) from error


app.add_api_websocket_route("/ws", dashboard_stream)
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
