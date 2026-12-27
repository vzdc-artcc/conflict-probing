"""Why each aircraft is predicted as it is. Only for /debug."""
import json
import os

from config import (CONFLICT_CHECKS_PER_STEP, DEBUG_FILE, LATERAL_SEPARATION_YELLOW_NM, VERTICAL_SEPARATION_YELLOW_FT)
from core.performance import get_performance, interpolate
from core.position_prediction import altitude_guess, is_level
from utils.great_circle import get_distances, haversine_distance

NEAREST_AIRCRAFT = 5
# where the speed changes in another way: the 250 knot limit, the flight levels, and constant Mach
STAGE_ALTITUDES = (10000, 18000, 29000)


def explain_flight(flight):
    ac, altitude, star, course = flight.ac, flight.altitude, flight.star, flight.course
    level = is_level(ac['vertical_speed'])
    distances = get_distances(ac['latitude'], ac['longitude'], flight.waypoints)
    waypoints = [(waypoint['name'], nm) for waypoint, nm in zip(flight.waypoints, distances)]
    name, curves = None, None
    if not level:
        name, curves = get_performance(ac.get('aircraft_type'), ac['vertical_speed'] > 0, altitude, ac['ground_speed'])
    if star is None:
        star_use = 'NO_STAR'
    elif course in ('HEADING', 'TURNING'):
        star_use = 'ON_HEADING'
    elif level:
        star_use = 'LEVEL'
    elif ac['star_descent']:
        star_use = 'FOLLOWED'
    elif altitude_guess(altitude, ac['vertical_speed'], flight.assigned, 0) == 'UNKNOWN_DESCENT':
        star_use = 'NO_RESTRICTIONS_AHEAD'
    else:
        star_use = 'CLIMBING' if ac['vertical_speed'] > 0 else 'ASSIGNED_ALTITUDE_BELOW'

    return {
        'callsign': flight.callsign,
        'aircraft_type': ac.get('aircraft_type'),
        'filed_speed': ac.get('filed_speed'),
        'departure': ac['departure'],
        'arrival': ac['arrival'],
        'route': ac['route'],
        'latitude': ac['latitude'],
        'longitude': ac['longitude'],
        'heading': ac['heading'],
        'performance': name,
        'usual_rate': curves and round(interpolate(curves['rate'], altitude)),
        'ground_speed': ac['ground_speed'],
        'altitude': ac['altitude'],
        'altimeter': flight.altimeter,
        'indicated_altitude': round(altitude),
        'assigned_altitude': flight.assigned,
        'above_assigned_altitude': ac.get('above_assigned_altitude', False),
        'vertical_speed': ac['vertical_speed'],
        'average_vertical_speed': round(ac.get('average_vertical_speed') or ac['vertical_speed']),
        'track': ac['track'],
        'course': course,
        'next_waypoint': flight.waypoints[0]['name'],
        'remaining_fixes': [{**{key: waypoint[key] for key in ('name', 'latitude', 'longitude')}, 'nm': round(nm, 1)}
                            for waypoint, nm in zip(flight.waypoints, distances)],
        'route_deviation': ac['route_deviation'],
        'star': star[0] if star else None,
        'star_use': star_use,
        'crossings': ac['star_descent']['crossings'] if ac['star_descent'] else [],
        'descent_due_minutes': None if flight.descent_due is None else round(flight.descent_due, 1),
        'is_inside': flight.is_inside,
        'is_probed': flight.is_probed,
        'stages': _get_stages(ac, flight.steps, waypoints),
        'steps': [{
            'mins': step['mins'], 'nm': round(step['nm'], 1),
            'latitude': round(step['latitude'], 4), 'longitude': round(step['longitude'], 4),
            'altitude': round(step['altitude']), 'ground_speed': round(step['ground_speed']),
            'vertical_speed': round(step['vertical_speed']), 'why': step['why'],
            'to': next((name for name, nm in waypoints if nm > step['nm']), None), 'nearly_inside': inside,
        } for step, inside in list(zip(flight.steps, flight.nearly_inside))[::CONFLICT_CHECKS_PER_STEP]],
        'conflicts': [],
    }


def add_conflicts(explanations, conflicts, shown, updates):
    """conflicts are those found now, shown those in /data, and updates how often each pair was seen."""
    for key in {**conflicts, **shown}:
        info, other = (shown.get(key) or conflicts[key]), (shown.get(key[::-1]) or conflicts.get(key[::-1]))
        if key[0] not in explanations or other is None:
            continue
        conflict, position = info['conflict'], other['conflict']
        explanations[key[0]]['conflicts'].append({
            'callsign': key[1],
            # CONFIRMING isn't in /data yet, HELD is still in it but isn't found now
            'state': 'HELD' if key not in conflicts else 'SHOWN' if key in shown else 'CONFIRMING',
            'updates_seen': updates.get(tuple(sorted(key))),
            'level': conflict['conflict_level'],
            'confidence': conflict['confidence'],
            'confidence_reasons': conflict['confidence_reasons'],
            'mins': conflict['conflict_time_minutes_ahead'],
            'nm': round(haversine_distance(conflict['p_latitude'], conflict['p_longitude'],
                                           position['p_latitude'], position['p_longitude']), 1),
            'altitude_diff': round(conflict['conflict_altitude_diff']),
            # only for the aircraft that a what-if moves
            'own_steps': conflict.get('p_steps'),
            'steps': position.get('p_steps'),
        })


def save(explanations):
    # on disk, as they are large
    with open(DEBUG_FILE, 'w') as file:
        json.dump(explanations, file)


def get_explanation(callsign):
    """One aircraft with its conflicts and the nearest others, all callsigns if blank, or None if unknown."""
    if not os.path.exists(DEBUG_FILE):
        return None
    with open(DEBUG_FILE) as file:
        explanations = json.load(file)
    if not callsign:
        return sorted(explanations)
    explanation = explanations.get(callsign)
    if not explanation:
        return None
    for conflict in explanation['conflicts']:
        conflict['steps'] = conflict['steps'] or [{key: step[key] for key in ('mins', 'latitude', 'longitude', 'altitude')}
                             for step in explanations.get(conflict['callsign'], {}).get('steps', [])]
    return {**explanation, 'nearest': _get_nearest(explanation, explanations)}


def _get_nearest(explanation, explanations):
    """The aircraft that get nearest to a conflict without one."""
    nearest = []
    skipped = {explanation['callsign'], *(conflict['callsign'] for conflict in explanation['conflicts'])}
    for other in explanations.values():
        if other['callsign'] in skipped:
            continue
        best = None
        for step, step2 in zip(explanation['steps'], other['steps']):
            altitude_diff = abs(step['altitude'] - step2['altitude'])
            nm = haversine_distance(step['latitude'], step['longitude'], step2['latitude'], step2['longitude'])
            # 1 is the edge of a yellow conflict
            separation = max(nm / LATERAL_SEPARATION_YELLOW_NM, altitude_diff / VERTICAL_SEPARATION_YELLOW_FT)
            if best is None or separation < best['separation']:
                best = {'callsign': other['callsign'], 'separation': round(separation, 2), 'mins': step['mins'],
                        'nm': round(nm, 1), 'altitude_diff': altitude_diff,
                        'is_outside': not step['nearly_inside'] and not step2['nearly_inside']}
        if best:
            nearest.append(best)
    return sorted(nearest, key=lambda other: other['separation'])[:NEAREST_AIRCRAFT]


def _get_stages(ac, predicted, waypoints):
    """The parts of the prediction with one reason, and one kind of speed change.

    fixes has the last fix before the stage (None for the present position), those that it passes, and the next one.
    """
    def get_kind(step):
        band = sum(step['altitude'] >= altitude for altitude in STAGE_ALTITUDES) if step['vertical_speed'] else None
        return step['why'], step['crossing'], band

    groups = []  # [first step, first step of the next stage]
    for step, following in zip(predicted, predicted[1:]):
        if groups and get_kind(groups[-1][0]) == get_kind(step):
            groups[-1][1] = following
        else:
            groups.append([step, following])

    before = ac['current_route_segment'][0]['name']
    passed = [(None if before == 'PPOS' else before, 0)] + waypoints
    stages = []
    for start, end in groups:
        first = max(i for i, (_, nm) in enumerate(passed) if nm <= start['nm'])
        last = next((i for i, (_, nm) in enumerate(passed) if nm > end['nm']), len(passed) - 1)
        minutes = end['mins'] - start['mins']
        stages.append({
            'why': start['why'], 'crossing': start['crossing'],
            'start_mins': start['mins'], 'end_mins': end['mins'],
            'start_altitude': round(start['altitude']), 'end_altitude': round(end['altitude']),
            'start_ground_speed': round(start['ground_speed']), 'end_ground_speed': round(end['ground_speed']),
            'average_rate': round((end['altitude'] - start['altitude']) / minutes),
            'start_nm': round(start['nm'], 1), 'end_nm': round(end['nm'], 1),
            'latitude': round(start['latitude'], 4), 'longitude': round(start['longitude'], 4),
            'fixes': [name for name, _ in passed[first:last + 1]],
        })
    return stages
