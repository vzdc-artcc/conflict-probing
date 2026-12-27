"""Alerts are often late because a level aircraft starts to climb or descend, so this flies it as if it did."""
from typing import NamedTuple

from config import CLIMB_AGAIN_MIN_FT, DESCENT_END_NM, DESCENT_NM_PER_1000_FT, WHAT_IF_MINUTES
from core.boundary import get_nearly_inside
from core.flight_simulation import simulate
from utils.great_circle import get_distances


class WhatIf(NamedTuple):
    reason: str
    steps: list
    nearly_inside: list


def get_what_if(flight, crossings, boundaries, minutes):
    """COULD_CLIMB below its hard altitude, COULD_DESCEND near its usual descent point or a STAR restriction, or None."""
    altitude, assigned = flight.altitude, flight.assigned
    if assigned is not None and assigned >= altitude + CLIMB_AGAIN_MIN_FT:
        reason, start = 'COULD_CLIMB', 0
    else:
        due = [time for time in (_get_usual_descent(flight), flight.descent_due) if time is not None]
        if not due:
            return None
        reason, start = 'COULD_DESCEND', min(due)
        if assigned is not None and assigned < altitude:
            crossings = []  # the hard altitude comes first
    if start >= WHAT_IF_MINUTES:
        return None
    soon = [minute for minute in minutes if minute <= WHAT_IF_MINUTES]
    steps = simulate(flight.ac, flight.waypoints, altitude, assigned, crossings, soon, (start, reason == 'COULD_CLIMB'))
    return WhatIf(reason, steps, get_nearly_inside(steps, flight.is_inside, boundaries))


def _get_usual_descent(flight):
    """In how many minutes, or None if the route doesn't reach the arrival."""
    ac, waypoints = flight.ac, flight.waypoints
    if not ac['arrival'] or not ac['ground_speed'] or waypoints[-1]['name'] != ac['arrival']:
        return None
    nm = get_distances(ac['latitude'], ac['longitude'], waypoints)[-1]
    return max(0, (nm - DESCENT_END_NM - flight.altitude / 1000 * DESCENT_NM_PER_1000_FT) / ac['ground_speed'] * 60)
