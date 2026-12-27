import requests

from config import PROBE_ARTCC, TRACK_FLOOR_FT, VATSIM_DATA_URL
from core.boundary import is_inside_boundary, is_near_boundary
from utils.faa import get_artcc_boundary
from utils.vertical_speed import batch_compute_vertical_speed

VATSIM_TIMEOUT_SECONDS = 10


def fetch_vatsim_data():
    """IFR aircraft that are inside the boundary, or near enough to get there."""
    low_boundary = get_artcc_boundary(PROBE_ARTCC, "LOW")
    high_boundary = get_artcc_boundary(PROBE_ARTCC, "HIGH")

    response = requests.get(VATSIM_DATA_URL, timeout=VATSIM_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()

    pilots = []

    for pilot in data['pilots']:
        lat = pilot.get('latitude')
        lon = pilot.get('longitude')
        altitude = pilot.get('altitude')
        ground_speed = pilot.get('groundspeed')
        heading = pilot.get('heading')

        plan = pilot.get('flight_plan')
        if plan is None or plan.get('flight_rules') == 'V':
            continue
        elif None in (lat, lon, altitude, ground_speed, heading):
            continue

        is_inside = is_inside_boundary(lat, lon, altitude, low_boundary, high_boundary)
        if not is_inside and (altitude < TRACK_FLOOR_FT or not is_near_boundary(lat, lon, low_boundary, high_boundary)):
            continue
        pilots.append({
            'callsign': pilot.get('callsign'),
            'latitude': lat,
            'longitude': lon,
            'altitude': altitude,
            'altimeter': pilot.get('qnh_i_hg'),
            'ground_speed': ground_speed,
            'heading': heading,
            'departure': plan.get('departure'),
            'arrival': plan.get('arrival'),
            'route': plan.get('route'),
            'cruising_altitude': plan.get('altitude'),
            'aircraft_type': plan.get('aircraft_short'),
            'filed_speed': plan.get('cruise_tas'),
            'vertical_speed': 0,
            'last_updated': pilot.get('last_updated'),
            'is_inside': is_inside,
        })

    return batch_compute_vertical_speed(pilots)
