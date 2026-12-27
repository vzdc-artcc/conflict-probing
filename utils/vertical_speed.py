import json
import os
import time
from datetime import datetime

from config import ABOVE_ASSIGNED_UPDATES, VERTICAL_SPEED_CACHE_FILE
from core.position_prediction import (indicated_altitude, is_climbing_above_assigned, parse_cruising_altitude,
                                      track_between_points)
from utils.great_circle import haversine_distance

VERTICAL_SPEED_HISTORY_MAX_AGE_SECONDS = 600
# closer positions give no reliable track
MIN_TRACK_NM = 0.5
# a longer time can include turns
TRACK_MAX_AGE_SECONDS = 90


def batch_compute_vertical_speed(aircraft_list):
    """Set what follows from earlier positions: vertical speeds, tracks and above_assigned_altitude."""
    dirpath = os.path.dirname(VERTICAL_SPEED_CACHE_FILE)
    if dirpath:
        os.makedirs(dirpath, exist_ok=True)

    if os.path.exists(VERTICAL_SPEED_CACHE_FILE):
        with open(VERTICAL_SPEED_CACHE_FILE, 'r') as f:
            data = json.load(f)
    else:
        data = {}

    cutoff = time.time() - VERTICAL_SPEED_HISTORY_MAX_AGE_SECONDS
    data = {
        callsign: entry
        for callsign, entry in data.items()
        if isinstance(entry, dict)
        and entry.get('timestamp', 0) >= cutoff
    }

    for aircraft in aircraft_list:
        update_history(aircraft, data)

    with open(VERTICAL_SPEED_CACHE_FILE, 'w') as f:
        json.dump(data, f)

    return aircraft_list


def update_history(aircraft, data):
    updated = _timestamp(aircraft.pop('last_updated', None))
    entry = data.get(aircraft['callsign'])

    # a refresh can return the same VATSIM data again
    if entry is None or updated > entry['timestamp']:
        vertical_speed = compute_vertical_speed(aircraft['altitude'], updated, entry)
        altitude = indicated_altitude(aircraft['altitude'], aircraft.get('altimeter'))
        assigned = parse_cruising_altitude(aircraft.get('cruising_altitude'))
        above = is_climbing_above_assigned(altitude, vertical_speed, assigned)
        entry = data[aircraft['callsign']] = {
            'altitude': aircraft['altitude'],
            'timestamp': updated,
            'latitude': aircraft.get('latitude'),
            'longitude': aircraft.get('longitude'),
            'track': compute_track(aircraft, updated, entry),
            'previous_track': (entry or {}).get('track'),
            'vertical_speed': vertical_speed,
            'average_vertical_speed': compute_average(vertical_speed, entry),
            'updates_above_assigned': (entry or {}).get('updates_above_assigned', 0) + 1 if above else 0,
        }

    aircraft['vertical_speed'] = entry.get('vertical_speed', 0)
    aircraft['average_vertical_speed'] = entry.get('average_vertical_speed', aircraft['vertical_speed'])
    aircraft['track'] = entry.get('track')
    aircraft['previous_track'] = entry.get('previous_track')
    aircraft['above_assigned_altitude'] = entry.get('updates_above_assigned', 0) >= ABOVE_ASSIGNED_UPDATES


def compute_vertical_speed(altitude, updated, previous):
    """Feet per minute since the previous entry, or 0 without a recent one."""
    if previous is None or updated - previous['timestamp'] >= VERTICAL_SPEED_HISTORY_MAX_AGE_SECONDS:
        return 0
    return int((altitude - previous['altitude']) / (updated - previous['timestamp']) * 60)


def compute_average(vertical_speed, previous):
    """Smoothed over about a minute. A new climb or descent starts again."""
    average = (previous or {}).get('average_vertical_speed', 0)
    return (vertical_speed + average) / 2 if vertical_speed * average > 0 else vertical_speed


def compute_track(aircraft, updated, previous):
    """The direction over the ground since the previous entry, or None."""
    positions = [position.get(key) for position in (previous or {}, aircraft) for key in ('latitude', 'longitude')]
    if None in positions or updated - previous['timestamp'] > TRACK_MAX_AGE_SECONDS \
            or haversine_distance(*positions) < MIN_TRACK_NM:
        return None
    return round(track_between_points(*positions), 1)


def _timestamp(last_updated):
    try:
        return datetime.fromisoformat(last_updated).timestamp()
    except (TypeError, ValueError):
        return time.time()
