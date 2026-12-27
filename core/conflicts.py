from itertools import combinations

from config import FIRM_CONFLICT_MINUTES
from core.collision import get_collision_status, get_status_text
from core.flight import get_p_steps
from core.position_prediction import altitude_guess


def find_conflicts(flights):
    """The most important moment of each conflict, by (callsign, other callsign), so each pair is in it twice."""
    conflicts = _find_predicted_conflicts(flights)
    return conflicts | _find_what_if_conflicts(flights, conflicts)


def _find_predicted_conflicts(flights):
    conflicts = {}
    starts = {}  # when each pair that is in conflict lost separation
    for check in range(max((len(flight.steps) for flight in flights), default=0)):
        present = [(flight, flight.steps[check], flight.nearly_inside[check])
                   for flight in flights if check < len(flight.steps)]
        previous_starts, starts = starts, {}
        for (flight, step, is_near), (other, other_step, is_other_near) in combinations(present, 2):
            severity = get_collision_status(step, other_step) if is_near or is_other_near else 0
            if not severity:
                continue
            pair = (flight.callsign, other.callsign)
            start = starts[pair] = previous_starts.get(pair, step['mins'])
            reasons = []
            if start >= FIRM_CONFLICT_MINUTES:
                reasons = _get_guesses(flight, other_step['altitude'], start) + _get_guesses(other, step['altitude'], start)
            _add_conflict(conflicts, flight, other, step, other_step, severity, reasons)
            _add_conflict(conflicts, other, flight, other_step, step, severity, reasons)
    return conflicts


def _find_what_if_conflicts(flights, predicted):
    """For pairs that have no predicted conflict."""
    conflicts = {}
    for flight in flights:
        if not flight.what_if:
            continue
        reason, steps, nearly_inside = flight.what_if
        reasons = [{'callsign': flight.callsign, 'reason': reason}]
        p_steps = get_p_steps(steps)
        for other in flights:
            # two guesses at once are too unlikely
            if other is flight or other.ac['on_heading'] or (flight.callsign, other.callsign) in predicted:
                continue
            for step, other_step, is_near, is_other_near in zip(steps, other.steps, nearly_inside, other.nearly_inside):
                if step['why'] == 'LEVEL' or not (is_near or is_other_near):
                    continue
                severity = get_collision_status(step, other_step)
                if severity:
                    _add_conflict(conflicts, flight, other, step, other_step, severity, reasons, p_steps)
                    _add_conflict(conflicts, other, flight, other_step, step, severity, reasons)
    return conflicts


def _get_guesses(flight, other_altitude, start):
    """What the prediction of this aircraft assumes, for a conflict at other_altitude that starts at start."""
    altitude_reason = altitude_guess(flight.altitude, flight.ac['vertical_speed'], flight.assigned, other_altitude)
    if altitude_reason and flight.ac['star_descent']:
        altitude_reason = 'STAR_DESCENT'
    elif flight.descent_due is not None and flight.descent_due < start:
        altitude_reason = 'STAR_DESCENT_DUE'
    reasons = [altitude_reason, 'ON_HEADING' if flight.ac['on_heading'] else None]
    return [{'callsign': flight.callsign, 'reason': reason} for reason in reasons if reason]


def _add_conflict(conflicts, flight, other, step, other_step, severity, reasons, p_steps=None):
    """Keep firm over maybe, then the most severe, then the earliest, as steps are added in time order.

    p_steps is the path of a what-if.
    """
    pair = (flight.callsign, other.callsign)
    priority = (not reasons, severity)
    if pair in conflicts and priority <= conflicts[pair]['priority']:
        return
    conflicts[pair] = {'priority': priority, 'ac': flight.ac, 'conflict': {
        'conflicting_callsign': other.callsign,
        'conflict_time_minutes_ahead': step['mins'],
        'conflict_level': get_status_text(severity),
        'conflict_altitude_diff': abs(step['altitude'] - other_step['altitude']),
        'confidence': 'MAYBE' if reasons else 'FIRM',
        'confidence_reasons': reasons,
        'p_latitude': step['latitude'],
        'p_longitude': step['longitude'],
        'p_altitude': step['altitude'],
        **({'p_steps': p_steps} if p_steps else {}),
    }}


def group_by_aircraft(conflicts):
    """Each aircraft once, with its most important conflict, and with all of them in "conflicts"."""
    by_callsign = {}
    for info in conflicts.values():
        by_callsign.setdefault(info['ac']['callsign'], []).append(info)

    aircraft = []
    for infos in by_callsign.values():
        infos.sort(key=lambda info: info['conflict']['conflict_time_minutes_ahead'])
        infos.sort(key=lambda info: info['priority'], reverse=True)
        ordered = [info['conflict'] for info in infos]
        # p_steps of a what-if must not replace the predicted ones
        first = {key: value for key, value in ordered[0].items() if key != 'p_steps'}
        aircraft.append({**infos[0]['ac'], **first, 'conflicts': ordered})
    return aircraft
