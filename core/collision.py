from config import VERTICAL_SEPARATION_RED_FT, VERTICAL_SEPARATION_YELLOW_FT
from utils.collision_status import is_red_alert, is_yellow_alert
from utils.great_circle import haversine_distance


def get_collision_status(step, other):
    """0, 1 (yellow) or 2 (red)."""
    vertical_distance = abs(step['altitude'] - other['altitude'])
    if vertical_distance >= max(VERTICAL_SEPARATION_RED_FT, VERTICAL_SEPARATION_YELLOW_FT):
        return 0  # skip the distance calculation for most pairs

    lateral_distance = haversine_distance(step['latitude'], step['longitude'], other['latitude'], other['longitude'])
    if is_red_alert(lateral_distance, vertical_distance):
        return 2
    return 1 if is_yellow_alert(lateral_distance, vertical_distance) else 0


def get_status_text(status):
    return {2: "RED", 1: "YELLOW"}.get(status)
