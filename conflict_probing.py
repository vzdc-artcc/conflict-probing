import time
from itertools import combinations

from config import CONFLICT_CHECKS_PER_STEP, PREDICTION_MINUTES_AHEAD, PREDICTION_PRECISION_MINUTES
from core.collision import get_collision_status, get_status_text
from core.flightplan_route import route_to_lat_lon
from core.position_prediction import (indicated_altitude, parse_cruising_altitude, predict_altitude,
                                      predict_lat_long)
from core.route_segment import get_current_route_segment
from core.vatsim_data_fetch import fetch_vatsim_data


def get_aircraft_conflict_status():
    data = fetch_vatsim_data()

    # every step is reported in p_steps; conflicts are also checked between steps
    steps = round(PREDICTION_MINUTES_AHEAD / PREDICTION_PRECISION_MINUTES) + 1
    checks = (steps - 1) * CONFLICT_CHECKS_PER_STEP + 1

    flights = []
    for ac in data:
        altimeter = ac.pop('altimeter')
        ac['route_lat_lon'] = route_to_lat_lon(f"{ac['departure']} {ac['route']} {ac['arrival']}")
        ac['p_steps'] = [{'latitude': None, 'longitude': None, 'altitude': None} for _ in range(steps)]

        result = get_current_route_segment(ac['route_lat_lon'], (ac['latitude'], ac['longitude']))
        if result is None:
            continue
        ac['current_route_segment'], ac['current_route_segment_nm_deviation'] = result

        next_waypoint = ac['current_route_segment'][1]
        flights.append((
            ac,
            ac['route_lat_lon'][ac['route_lat_lon'].index(next_waypoint):],
            indicated_altitude(ac['altitude'], altimeter),
            parse_cruising_altitude(ac['cruising_altitude']),
        ))

    conflicts = {}
    for check in range(checks):
        minute = round(check * PREDICTION_PRECISION_MINUTES / CONFLICT_CHECKS_PER_STEP, 3)
        step = check // CONFLICT_CHECKS_PER_STEP if check % CONFLICT_CHECKS_PER_STEP == 0 else None

        predicted = []
        for ac, next_waypoints, altitude, cruise in flights:
            position = predict_lat_long(ac['latitude'], ac['longitude'], ac['ground_speed'], next_waypoints, minute)
            alt = predict_altitude(altitude, ac['vertical_speed'], cruise, minute)
            if position is None or alt is None:
                continue
            lat, lon = position

            if step is not None:
                ac['p_steps'][step] = {'latitude': lat, 'longitude': lon, 'altitude': alt, 'mins': minute}
            ac['p_latitude'] = lat
            ac['p_longitude'] = lon
            ac['p_altitude'] = alt
            predicted.append((ac, (lat, lon, alt)))

        for (ac, position), (ac2, position2) in combinations(predicted, 2):
            severity = get_collision_status(position, position2)
            if severity > 0:
                altitude_diff = abs(position[2] - position2[2])
                _consider_conflict(conflicts, ac, ac2, severity, minute, altitude_diff)
                _consider_conflict(conflicts, ac2, ac, severity, minute, altitude_diff)

    conflicting_aircraft = [info['ac'] for info in conflicts.values()]

    non_conflicting_aircraft = []
    non_conflicting_callsigns = set()
    for ac, *_ in flights:
        if ac['callsign'] in conflicts or ac['callsign'] in non_conflicting_callsigns or 'p_latitude' not in ac:
            continue
        non_conflicting_aircraft.append(ac)
        non_conflicting_callsigns.add(ac['callsign'])

    return conflicting_aircraft, non_conflicting_aircraft, time.time()


def _consider_conflict(conflicts, ac, other_ac, severity, minute, altitude_diff):
    """Keep each aircraft's most severe conflict. Checks run in time order, so the first one is the earliest."""
    existing = conflicts.get(ac['callsign'])
    if existing is not None and severity <= existing['severity']:
        return

    ac_copy = dict(ac)
    ac_copy['conflicting_callsign'] = other_ac['callsign']
    ac_copy['conflict_time_minutes_ahead'] = minute
    ac_copy['conflict_level'] = get_status_text(severity)
    ac_copy['conflict_altitude_diff'] = altitude_diff
    conflicts[ac['callsign']] = {'severity': severity, 'ac': ac_copy}
