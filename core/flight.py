from dataclasses import dataclass

from config import CONFLICT_CHECKS_PER_STEP, PREDICTION_MINUTES_AHEAD, PREDICTION_PRECISION_MINUTES, VS_ZERO_RANGE
from core.boundary import get_nearly_inside
from core.course import get_next_waypoints, get_route_deviation
from core.flight_simulation import set_crossing_times, simulate
from core.flightplan_route import decode_route
from core.position_prediction import (altitude_guess, indicated_altitude, is_level, is_level_at_assigned,
                                      parse_cruising_altitude)
from core.route_segment import get_current_route_segment
from core.star_descent import add_star_fixes, get_crossings, get_latest_descent, get_star
from core.what_if import WhatIf, get_what_if

REPORTED_STEPS = round(PREDICTION_MINUTES_AHEAD / PREDICTION_PRECISION_MINUTES) + 1
CHECK_MINUTES = [round(check * PREDICTION_PRECISION_MINUTES / CONFLICT_CHECKS_PER_STEP, 3)
                 for check in range((REPORTED_STEPS - 1) * CONFLICT_CHECKS_PER_STEP + 1)]


@dataclass
class Flight:
    """One aircraft and its prediction. ac is what /data returns."""
    ac: dict
    is_inside: bool
    altimeter: float | None
    altitude: float  # indicated
    assigned: int | None
    course: str
    waypoints: list
    star: tuple | None
    descent_due: float | None  # minutes until a level aircraft must start down for its STAR
    steps: list
    nearly_inside: list  # for each step
    what_if: WhatIf | None = None

    @property
    def callsign(self):
        return self.ac['callsign']

    @property
    def is_probed(self):
        return any(self.nearly_inside)


def predict_flight(ac, boundaries):
    altimeter, is_inside = ac.pop('altimeter'), ac.pop('is_inside')
    route, after_gap = decode_route(f"{ac['departure']} {ac['route']} {ac['arrival']}")
    star = get_star(ac['route'], ac['arrival'])
    ac['route_lat_lon'] = add_star_fixes(route, star[1], ac['arrival']) if star else route

    segment, deviation = get_current_route_segment(ac['route_lat_lon'], (ac['latitude'], ac['longitude'])) or (None, None)
    waypoints, course = get_next_waypoints(ac, segment)
    del ac['previous_track']
    if segment is None or waypoints[0] is not segment[1]:
        segment = ({'name': 'PPOS', 'latitude': ac['latitude'], 'longitude': ac['longitude']}, waypoints[0])
    on_heading = course in ('HEADING', 'TURNING')
    ac['current_route_segment'], ac['current_route_segment_nm_deviation'] = segment, deviation
    ac['on_heading'] = on_heading
    ac['route_deviation'] = get_route_deviation(ac, after_gap) if on_heading else None

    vertical_speed = ac['vertical_speed']
    altitude = indicated_altitude(ac['altitude'], altimeter, is_climbing=vertical_speed > VS_ZERO_RANGE[1])
    assigned = parse_cruising_altitude(ac['cruising_altitude'])
    if is_level_at_assigned(altitude, vertical_speed, assigned):
        altitude = assigned
    crossings = []
    if star and not on_heading:
        crossings = get_crossings(ac['latitude'], ac['longitude'], ac['ground_speed'], waypoints, star[1])
    follows_star = crossings and altitude_guess(altitude, vertical_speed, assigned, 0) == 'UNKNOWN_DESCENT'
    ac['star_descent'] = {'star': star[0], 'crossings': crossings} if follows_star else None

    steps = simulate(ac, waypoints, altitude, assigned, crossings if follows_star else [], CHECK_MINUTES)
    if follows_star:
        set_crossing_times(crossings, steps)
    _set_predicted_positions(ac, steps)

    flight = Flight(
        ac=ac, is_inside=is_inside, altimeter=altimeter, altitude=altitude, assigned=assigned, course=course,
        waypoints=waypoints, star=star, steps=steps, nearly_inside=get_nearly_inside(steps, is_inside, boundaries),
        descent_due=get_latest_descent(altitude, crossings) if is_level(vertical_speed) else None)
    if flight.is_probed and is_level(vertical_speed) and not on_heading:
        flight.what_if = get_what_if(flight, crossings, boundaries, CHECK_MINUTES)
    return flight


def get_p_steps(steps):
    return [{key: step[key] for key in ('latitude', 'longitude', 'altitude', 'mins')}
            for step in steps[::CONFLICT_CHECKS_PER_STEP]]


def _set_predicted_positions(ac, steps):
    p_steps = get_p_steps(steps)
    missing = [{'latitude': None, 'longitude': None, 'altitude': None}] * (REPORTED_STEPS - len(p_steps))
    ac['p_steps'] = p_steps + missing
    if steps:
        last = steps[-1]
        ac['p_latitude'], ac['p_longitude'], ac['p_altitude'] = last['latitude'], last['longitude'], last['altitude']
