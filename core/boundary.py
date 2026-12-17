from config import ALTITUDE_FLOOR_FT, HIGH_BOUNDARY_FLOOR_FT, PROBE_ARTCC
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
