import math

from config import WAYPOINT_TOLERANCE_NM
from utils.geo_constants import EARTH_RADIUS_NM


def nm_to_radians(nm):
    return nm * math.pi / 10800.0


def radians_to_nm(angle_rad):
    return angle_rad * (10800.0 / math.pi)


def _clamp(value):
    # rounding can push a cosine just outside [-1, 1], which math.acos/asin reject
    return max(-1.0, min(1.0, value))


def _dot(u, v):
    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]


def latlon_to_unit(lat_deg, lon_deg):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    return math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)


def angle_between(u, v):
    return math.acos(_clamp(_dot(u, v)))


def great_circle_destination(lat, lon, bearing, distance_nm):
    bearing_rad = math.radians(bearing)
    lat_rad = math.radians(lat)
    lon_rad = math.radians(lon)
    distance_rad = distance_nm / EARTH_RADIUS_NM

    new_lat_rad = math.asin(_clamp(math.sin(lat_rad) * math.cos(distance_rad) +
                                   math.cos(lat_rad) * math.sin(distance_rad) * math.cos(bearing_rad)))

    new_lon_rad = lon_rad + math.atan2(math.sin(bearing_rad) * math.sin(distance_rad) * math.cos(lat_rad),
                                       math.cos(distance_rad) - math.sin(lat_rad) * math.sin(new_lat_rad))

    return math.degrees(new_lat_rad), math.degrees(new_lon_rad)


def haversine_distance(lat1, lon1, lat2, lon2):
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2.0) ** 2 + \
        math.cos(phi1) * math.cos(phi2) * \
        math.sin(delta_lambda / 2.0) ** 2
    a = min(1.0, a)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return EARTH_RADIUS_NM * c


def get_distances(latitude, longitude, waypoints):
    """NM along the route from a position to each waypoint."""
    nm, distances = 0, []
    for waypoint in waypoints:
        nm += haversine_distance(latitude, longitude, waypoint['latitude'], waypoint['longitude'])
        latitude, longitude = waypoint['latitude'], waypoint['longitude']
        distances.append(nm)
    return distances


def nearest_point_on_path(position_start, position_end, point):
    """(latitude, longitude) of the nearest point between start and end."""
    u, w, p = (latlon_to_unit(*position) for position in (position_start, position_end, point))
    length = angle_between(u, w)
    if length < 1e-9:
        return position_start
    v = tuple((w_i - math.cos(length) * u_i) / math.sin(length) for w_i, u_i in zip(w, u))
    along = math.atan2(_dot(v, p), _dot(u, p))
    if not 0 <= along <= length:
        return position_start if angle_between(u, p) < angle_between(w, p) else position_end
    x, y, z = (math.cos(along) * u_i + math.sin(along) * v_i for u_i, v_i in zip(u, v))
    return math.degrees(math.asin(_clamp(z))), math.degrees(math.atan2(y, x))


WAYPOINT_TOLERANCE_RAD = nm_to_radians(WAYPOINT_TOLERANCE_NM)


def is_point_on_path(position_start, position_end, point):
    u = latlon_to_unit(*position_start)
    w = latlon_to_unit(*position_end)
    p = latlon_to_unit(*point)

    cos_arc = _dot(u, w)
    v_raw = tuple(w_i - cos_arc * u_i for w_i, u_i in zip(w, u))
    norm_v = math.sqrt(_dot(v_raw, v_raw))
    if norm_v < 1e-12:
        return (angle_between(u, p) <= WAYPOINT_TOLERANCE_RAD) or (angle_between(w, p) <= WAYPOINT_TOLERANCE_RAD), 0.0
    v = tuple(v_i / norm_v for v_i in v_raw)

    A = _dot(u, p)
    B = _dot(v, p)
    C = _clamp(math.hypot(A, B))

    th = math.atan2(B, A) % (2 * math.pi)
    d = math.atan2(_dot(w, v), _dot(w, u)) % (2 * math.pi)

    if d <= math.pi:
        in_arc = (0 <= th <= d)
    else:
        in_arc = not (d < th < 2 * math.pi)

    if in_arc:
        perp_angle = math.acos(C)
        return perp_angle <= WAYPOINT_TOLERANCE_RAD + 1e-12, radians_to_nm(perp_angle)
    else:
        return None
