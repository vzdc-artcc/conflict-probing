import math
import re

from config import PRESSURE_ALTITUDE_FLOOR_FT, VERTICAL_SEPARATION_YELLOW_FT, VERTICAL_TOLERANCE_FT, VS_ZERO_RANGE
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
    """Filed or assigned altitude in feet, or None if it isn't a plain altitude (pilots also file e.g. "VFR/085")."""
    match = re.fullmatch(r"(?:FL|F)?(\d{1,5})", str(filed_altitude or "").strip().upper())
    if not match:
        return None
    altitude = int(match[1])
    if altitude < 1000:  # filed as a flight level, e.g. "FL350" or "350"
        altitude *= 100
    return altitude or None


def indicated_altitude(altitude, altimeter_in_hg, is_climbing=False):
    """VATSIM reports true altitude, but flight levels use standard pressure, which a climbing aircraft will use soon."""
    if altitude < PRESSURE_ALTITUDE_FLOOR_FT and not is_climbing or not altimeter_in_hg:
        return altitude
    return altitude + (STANDARD_PRESSURE_IN_HG - altimeter_in_hg) * 1000


def is_level(vs):
    return VS_ZERO_RANGE[0] <= vs <= VS_ZERO_RANGE[1]


def is_climbing_above_assigned(alt, vs, assigned):
    """Whether the assigned altitude is out of date, or the pilot is climbing without a clearance."""
    return not is_level(vs) and vs > 0 and assigned is not None and alt > assigned + VERTICAL_TOLERANCE_FT


def is_level_at_assigned(alt, vs, assigned):
    """Whether it is level at, or a few feet above, its assigned altitude. That isn't a clearance to descend."""
    return is_level(vs) and assigned is not None and 0 <= alt - assigned <= VERTICAL_TOLERANCE_FT


def altitude_guess(alt, vs, assigned, other_alt):
    """Why a conflict at other_alt depends on a guess, or None. Temporary altitudes aren't in the VATSIM data."""
    if is_level(vs):
        return None
    if vs < 0:
        # an assigned altitude below the aircraft was entered for this descent
        return None if assigned is not None and assigned < alt else "UNKNOWN_DESCENT"
    if is_climbing_above_assigned(alt, vs, assigned):
        return "ABOVE_ASSIGNED_ALTITUDE"
    if assigned is None or abs(other_alt - assigned) >= VERTICAL_SEPARATION_YELLOW_FT:
        return "CLIMBING_THROUGH"
    return None


def predict_lat_long(lat, long, distance_remaining, next_waypoints):
    """Position after flying this many NM of the remaining route, or None past its end."""
    for waypoint in next_waypoints:
        wp_lat, wp_long = waypoint['latitude'], waypoint['longitude']
        distance = haversine_distance(lat, long, wp_lat, wp_long)
        if distance_remaining < distance:
            bearing = track_between_points(lat, long, wp_lat, wp_long)
            return great_circle_destination(lat, long, bearing, distance_remaining)

        distance_remaining -= distance
        lat, long = wp_lat, wp_long

    return None
