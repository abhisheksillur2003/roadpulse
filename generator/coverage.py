"""Karnataka telemetry coverage, using the same boundary shown on the map."""
import json
from pathlib import Path


_boundary_file = Path(__file__).resolve().parents[1] / "web" / "data" / "karnataka.geojson"
_geometry = json.loads(_boundary_file.read_text(encoding="utf-8"))["geometry"]
_polygons = [_geometry["coordinates"]] if _geometry["type"] == "Polygon" else _geometry["coordinates"]
_outline_points = [point for polygon in _polygons for point in polygon[0]]
_longitudes, _latitudes = zip(*_outline_points)
BOUNDS = (min(_latitudes), max(_latitudes), min(_longitudes), max(_longitudes))


def _ring_contains(ring, lat, lon):
    inside = False
    previous_lon, previous_lat = ring[-1]
    for current_lon, current_lat in ring:
        if (previous_lat > lat) != (current_lat > lat):
            intersection = previous_lon + (current_lon - previous_lon) * (lat - previous_lat) / (current_lat - previous_lat)
            if lon < intersection:
                inside = not inside
        previous_lon, previous_lat = current_lon, current_lat
    return inside


def contains(lat, lon):
    return any(
        _ring_contains(outline, lat, lon) and not any(_ring_contains(hole, lat, lon) for hole in holes)
        for outline, *holes in _polygons
    )
