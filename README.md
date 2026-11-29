# RoadPulse

RoadPulse is a road hazard monitoring prototype that uses vehicle telemetry to identify possible potholes, issue approaching-vehicle warnings, and prioritize road repairs. It combines GPS position, speed, heading, and acceleration to find repeated jolts at the same location. A location starts as suspected and is confirmed after reports from at least three different vehicles by default. Braking before a jolt helps identify speed breakers. Repeated smooth passes can lower confidence and resolve a confirmed hazard.

The default simulation follows 132 vehicles across 33 approximate routes in all 31 Karnataka districts. The dashboard opens to the full state. Use **Map area** to zoom to an individual route while the counts and feeds show statewide activity. The dashboard also supports replaying a recorded drive from a CSV file.

A Leaflet dashboard shows vehicle positions, hazard states, vehicle warnings, and repair tickets ranked by the number of vehicles reporting the hazard and recent traffic. FastAPI serves the dashboard and delivers updates over a WebSocket. Simulation state lives in memory and resets when the server restarts. The statewide simulation uses OpenStreetMap background tiles when online. Recorded drives use the local state boundary, route lines, and markers.

The telemetry validator uses the same Karnataka boundary as the map. The bundled GeoJSON extracts Karnataka from the simplified India ADM1 dataset published by geoBoundaries, based on DataMeet India community data. The boundary dataset is licensed under [CC BY 2.5 India](https://creativecommons.org/licenses/by/2.5/in/). [Boundary source and metadata](https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/)

## Architecture

```mermaid
flowchart TB
    csv["Recorded drive CSV"]

    subgraph server["Local FastAPI server"]
        fleet["Karnataka vehicle simulator"] --> live["Live telemetry processing"]
        upload["Check recording and read CSV"] --> replay["Replay telemetry processing"]
        live --> state["Live map state in memory"]
        geography["Bundled Karnataka boundary and routes"]
    end

    csv -->|"Upload from dashboard"| upload
    state -->|"WebSocket /ws"| dashboard["Leaflet dashboard: vehicles, hazards, warnings, and repair tickets"]
    replay -->|"Replay events as JSON"| dashboard
    geography --> dashboard
    tiles["OpenStreetMap tiles"] -. Simulation view only .-> dashboard
```

Both processing paths validate readings, detect jolts, group nearby reports, and generate warnings and repair tickets. Each CSV replay uses its own state.

## Run in VS Code on Windows

Install Python 3.12 or newer and open this repository folder in VS Code. In a PowerShell terminal at the repository root, run the setup once:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade "pip>=26.2"
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Use your installed Python version in the `py` command if it is newer than 3.12. Once the environment is ready, select **Tasks: Run Task → Run RoadPulse** from the VS Code Command Palette, or run:

```powershell
.\.venv\Scripts\python.exe -m uvicorn bridge.main:app --host 127.0.0.1 --port 8001
```

Open [the dashboard](http://127.0.0.1:8001). Vehicles appear within a few seconds. Warnings and tickets appear as the simulated fleet encounters hazards. Press `Ctrl+C` in the server terminal to stop it.

If the port is already in use, choose another local port in the terminal command and open the corresponding address in your browser.

To simulate a repair, set `$env:SIMULATE_REPAIR_AFTER_S = '180'` in the PowerShell session before launching the server from that terminal. After three minutes the simulator stops generating jolts for the first pothole, so passing vehicles can bring its confidence below the resolution threshold.

## Replay a recorded drive

1. Start RoadPulse in VS Code and open the dashboard.
2. Use **Replay a drive CSV** to select a recording. Use **Download sample CSV** to try the controls with sample data for a Mysuru route.
3. Watch the drive on the map. Pause or replay it and compare the marked spots with what you recorded on the route. **Back to simulation** returns to the Karnataka overview.

Save the recording as a UTF-8 CSV with these columns. Each row should combine GPS and acceleration readings from the same moment.

```csv
vehicle_id,ts,lat,lon,speed_kmh,heading_deg,accel_z_g
Test-Car-A,2024-01-15T10:00:00Z,12.311,76.64760,36,90,1.00
```

- Give each vehicle a stable ID. Use timestamps with `Z` or a timezone offset such as `+05:30`.
- Use decimal degrees for latitude and longitude, kilometres per hour for speed, and degrees clockwise from north for heading. Convert vertical acceleration to g, including gravity, so a phone resting still reads around `1.0` on the vertical axis. Use a world-vertical reading if the phone is tilted.
- Use frequent, time-aligned readings. A few seconds of speed readings before each jolt help RoadPulse tell speed breakers apart from potholes. One car can flag a suspected pothole. Confirmation normally needs three different vehicles within ten minutes.
- Files can contain up to 10,000 rows and be up to 1 MB. RoadPulse analyzes one file at a time and asks for a shorter drive if processing reaches the time or result limit. It sorts readings by their recorded time, reports skipped rows, and plays longer drives in 30 seconds. Processing happens in memory on the local server. The replay has its own results and leaves the statewide simulation running separately.

For a first road test, pick a short route with a known pothole, a speed breaker and a smooth section. Note their locations separately and compare those notes with the replay markers. The downloadable sample is synthetic and exercises the replay before you have a field recording.
