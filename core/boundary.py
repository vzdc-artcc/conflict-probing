import math

from config import (ALTITUDE_FLOOR_FT, CONFLICT_CHECKS_PER_STEP, FLOOR_TOLERANCE_FT, HIGH_BOUNDARY_FLOOR_FT,
                    MAX_MINUTES_OUTSIDE, PREDICTION_PRECISION_MINUTES, PROBE_ARTCC, TRACK_MARGIN_NM)
from utils.faa import get_artcc_boundary


def get_boundary_geojson():
    """The boundary that aircraft are probed in, as a GeoJSON FeatureCollection with a LOW and a HIGH polygon."""
    features = []
    for structure, floor_ft, ceiling_ft in (("LOW", ALTITUDE_FLOOR_FT, HIGH_BOUNDARY_FLOOR_FT),
                                            ("HIGH", HIGH_BOUNDARY_FLOOR_FT, None)):
        points = get_artcc_boundary(PROBE_ARTCC, structure)
        features.append({
            "type": "Feature",
            "properties": {"artcc": PROBE_ARTCC, "structure": structure, "floor_ft": floor_ft, "ceiling_ft": ceiling_ft},
            # GeoJSON is (lon, lat), and repeats the first point at the end
            "geometry": {"type": "Polygon", "coordinates": [[[lon, lat] for lat, lon in points + points[:1]]]},
        })
    return {"type": "FeatureCollection", "features": features}


def is_inside_boundary(lat, lon, altitude, low_boundary, high_boundary):
    if ALTITUDE_FLOOR_FT is not None and altitude < ALTITUDE_FLOOR_FT:
        return False
    return is_inside_polygon(lat, lon, high_boundary if altitude >= HIGH_BOUNDARY_FLOOR_FT else low_boundary)


def get_nearly_inside(steps, is_inside, boundaries):
    """For each step, whether the aircraft is inside within MAX_MINUTES_OUTSIDE of it. is_inside is for now."""
    inside = [is_inside and step['mins'] == 0
              or is_inside_boundary(step['latitude'], step['longitude'], step['altitude'] + FLOOR_TOLERANCE_FT, *boundaries)
              for step in steps]
    nearby = round(MAX_MINUTES_OUTSIDE * CONFLICT_CHECKS_PER_STEP / PREDICTION_PRECISION_MINUTES)
    return [any(inside[max(0, i - nearby):i + nearby + 1]) for i in range(len(inside))]


def is_near_boundary(lat, lon, *polygons):
    """Whether a point is within about TRACK_MARGIN_NM of the polygons' bounding box."""
    lats, lons = zip(*(point for polygon in polygons for point in polygon))
    margin = TRACK_MARGIN_NM / 60
    lon_margin = margin / math.cos(math.radians(lat))
    return min(lats) - margin <= lat <= max(lats) + margin and min(lons) - lon_margin <= lon <= max(lons) + lon_margin


def is_inside_polygon(lat, lon, polygon):
    """Ray casting: a point is inside if a line going east from it crosses the polygon's edges an odd number of times.

    polygon is a list of (lat, lon) with any number of points, in order around the boundary. It may be concave and
    doesn't need to repeat the first point. Edges are straight in lat/lon, and it must not cross the 180 degree meridian.
    """
    inside = False
    for (lat1, lon1), (lat2, lon2) in zip(polygon, polygon[1:] + polygon[:1]):
        if (lat1 > lat) != (lat2 > lat) and lon < lon1 + (lat - lat1) / (lat2 - lat1) * (lon2 - lon1):
            inside = not inside
    return inside
