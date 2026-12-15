import math
import re

from config import PRESSURE_ALTITUDE_FLOOR_FT, VERTICAL_TOLERANCE_FT, VS_ZERO_RANGE
from utils.great_circle import great_circle_destination, haversine_distance

STANDARD_PRESSURE_IN_HG = 29.92


def track_between_points(lat1, lon1, lat2, lon2):
    lat1_rad, lon1_rad, lat2_rad, lon2_rad = map(math.radians, (lat1, lon1, lat2, lon2))
    dlon = lon2_rad - lon1_rad
    y = math.sin(dlon) * math.cos(lat2_rad)
    x = math.cos(lat1_rad) * math.sin(lat2_rad) - math.sin(lat1_rad) * math.cos(lat2_rad) * math.cos(dlon)
    bearing_deg = math.degrees(math.atan2(y, x))
    return (bearing_deg + 360) % 360


def parse_cruising_altitude(filed_altitude):
    """Filed altitude in feet, or None if it isn't a plain altitude (pilots also file e.g. "VFR/085")."""
    match = re.fullmatch(r"(?:FL|F)?(\d{1,5})", str(filed_altitude or "").strip().upper())
    if not match:
        return None
    altitude = int(match[1])
    if altitude < 1000:  # filed as a flight level, e.g. "FL350" or "350"
        altitude *= 100
    return altitude or None


def indicated_altitude(altitude, altimeter_in_hg):
    """The altitude the pilot flies by: VATSIM reports true altitude, but flight levels use standard pressure."""
    if altitude < PRESSURE_ALTITUDE_FLOOR_FT or not altimeter_in_hg:
        return altitude
    return altitude + (STANDARD_PRESSURE_IN_HG - altimeter_in_hg) * 1000


def predict_altitude(alt, vs, cruise, mins):
    """Predicted altitude in feet, or None once a descending aircraft would have landed."""
    if VS_ZERO_RANGE[0] <= vs <= VS_ZERO_RANGE[1]:
        # level aircraft fly whole thousands, so remove small reporting errors
        level = round(alt / 1000) * 1000
        return level if abs(alt - level) <= VERTICAL_TOLERANCE_FT else alt

    pred_alt = alt + vs * mins
    if vs > 0 and cruise is not None:
        # already above the filed altitude: assume a climb to the next whole thousand
        level_off = cruise if cruise >= alt else math.ceil(alt / 1000) * 1000
        return min(pred_alt, level_off)
    return pred_alt if pred_alt > 0 else None


def predict_lat_long(lat, long, gs, next_waypoints, mins):
    """Position after flying the remaining route at constant speed, or None past its end."""
    distance_remaining = gs * mins / 60

    for waypoint in next_waypoints:
        wp_lat, wp_long = waypoint['latitude'], waypoint['longitude']
        distance = haversine_distance(lat, long, wp_lat, wp_long)
        if distance_remaining < distance:
            bearing = track_between_points(lat, long, wp_lat, wp_long)
            return great_circle_destination(lat, long, bearing, distance_remaining)

        distance_remaining -= distance
        lat, long = wp_lat, wp_long

    return None
