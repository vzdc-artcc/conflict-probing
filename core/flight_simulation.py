import math

from config import (CLIMB_ABOVE_ASSIGNED_MINUTES, MAX_ALTITUDE_FT, MAX_STAR_DESCENT_RATE_FPM, RATE_MEMORY_MINUTES,
                    VERTICAL_TOLERANCE_FT)
from core.performance import get_performance, interpolate
from core.position_prediction import is_climbing_above_assigned, is_level, predict_lat_long

# faster than this many times the usual rate is only for a moment, or bad data
MAX_RATE_FACTOR = 4


def simulate(ac, next_waypoints, altitude, assigned, crossings, minutes, start=None):
    """The predicted steps at these minutes, until the route ends or the aircraft lands.

    crossings are the STAR restrictions to follow. start is (minutes, is a climb) to make a level aircraft move.
    Each step has a reason in why:

    LEVEL: level now. CLIMB, DESCENT: continues. ASSIGNED: level at the hard altitude.
    ABOVE_ASSIGNED: climbs past the hard altitude, and then level where we guess that it stops.
    STAR_LEVEL: held level by the restriction at crossing. STAR_STEEP: steeper than usual to meet it.
    """
    vertical_speed = ac['vertical_speed']
    if is_level(vertical_speed):
        # level aircraft fly whole thousands
        level = round(altitude / 1000) * 1000
        altitude = level if abs(altitude - level) <= VERTICAL_TOLERANCE_FT else altitude
        climb = None
        curves = {}
    else:
        climb = vertical_speed > 0
        _, curves = get_performance(ac.get('aircraft_type'), climb, altitude, ac['ground_speed'])
        average = ac.get('average_vertical_speed') or vertical_speed
        rate_now = (abs(vertical_speed) + (abs(average) if average * vertical_speed > 0 else 0)) / 2
        factor = min(rate_now / interpolate(curves['rate'], altitude), MAX_RATE_FACTOR)
        speed_now = interpolate(curves['speed'], altitude)

    is_above_assigned = is_climbing_above_assigned(altitude, vertical_speed, assigned)
    top = MAX_ALTITUDE_FT if is_above_assigned or assigned is None else assigned
    bottom = assigned if assigned is not None and assigned < altitude else None

    steps = []
    flown = 0  # NM
    for i, minute in enumerate(minutes):
        position = predict_lat_long(ac['latitude'], ac['longitude'], flown, next_waypoints)
        if position is None or (climb is False and altitude <= 0):
            break
        if start and climb is None and minute >= start[0]:
            climb, factor = start[1], 1
            _, curves = get_performance(ac.get('aircraft_type'), climb, altitude, ac['ground_speed'])
            speed_now = interpolate(curves['speed'], altitude)
        ground_speed = ac['ground_speed']
        if climb is not None:
            ground_speed = ground_speed * interpolate(curves['speed'], altitude) / speed_now

        limit_name = None
        if climb is None:
            rate, why = 0, 'LEVEL'
        else:
            # its own rate at first, then more and more like its type
            rate = interpolate(curves['rate'], altitude) * factor ** math.exp(-minute / RATE_MEMORY_MINUTES)
            why = 'CLIMB' if climb else 'DESCENT'
        if climb:
            if is_above_assigned:
                why = 'ABOVE_ASSIGNED'
                if minute >= CLIMB_ABOVE_ASSIGNED_MINUTES and top == MAX_ALTITUDE_FT:
                    top = math.ceil(altitude / 1000) * 1000
            if altitude >= top:
                rate, why = 0, why if is_above_assigned else 'ASSIGNED'
        elif climb is False:
            ahead = [crossing for crossing in crossings if crossing['nm'] > flown]
            lowest = steep_to = None
            for crossing in ahead:
                if crossing['max_altitude'] is not None:
                    needed = (altitude - crossing['max_altitude']) / (crossing['nm'] - flown) * ground_speed / 60
                    needed = min(needed, MAX_STAR_DESCENT_RATE_FPM)
                    if needed > rate:
                        rate, why, limit_name, steep_to = needed, 'STAR_STEEP', crossing['name'], crossing['max_altitude']
            # The next one can have no minimum while a later one does. If it already descends well below one, it doesn't
            # follow it.
            minimums = [crossing for crossing in ahead if crossing['min_altitude'] is not None
                        and (start or crossing['min_altitude'] <= altitude + VERTICAL_TOLERANCE_FT)]
            highest = max(minimums, key=lambda crossing: crossing['min_altitude'], default=None)
            if highest:
                lowest = highest['min_altitude']
                if altitude <= lowest:
                    rate, why, limit_name = 0, 'STAR_LEVEL', highest['name']
            if bottom is not None and altitude <= bottom:
                rate, why, limit_name = 0, 'ASSIGNED', None

        steps.append({'mins': minute, 'nm': flown, 'latitude': position[0], 'longitude': position[1], 'altitude': altitude,
                      'ground_speed': ground_speed, 'vertical_speed': -rate if climb is False else rate,
                      'crossing': limit_name, 'why': why})
        if i + 1 == len(minutes):
            break
        duration = minutes[i + 1] - minute
        flown += ground_speed * duration / 60
        if climb:
            altitude = min(altitude + rate * duration, max(top, altitude))
        elif climb is False and rate:
            limits = [limit for limit in (lowest, bottom, steep_to) if limit is not None and limit <= altitude]
            altitude = max([altitude - rate * duration, *limits])
    return steps


def set_crossing_times(crossings, steps):
    """Replace the times at the current speed by those at the predicted speeds."""
    flown = 0
    remaining = list(crossings)
    for step, following in zip(steps, steps[1:]):
        flown += step['ground_speed'] * (following['mins'] - step['mins']) / 60
        while remaining and remaining[0]['nm'] <= flown:
            remaining.pop(0)['mins'] = following['mins']
