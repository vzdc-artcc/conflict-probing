import requests

from config import VATSIM_DATA_URL, PROBE_ARTCC, HIGH_BOUNDARY_FLOOR_FT, ALTITUDE_FLOOR_FT
from core.boundary import is_inside_polygon
from utils.faa import get_artcc_boundary
from utils.vertical_speed import batch_compute_vertical_speed

VATSIM_TIMEOUT_SECONDS = 10

def fetch_vatsim_data():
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

        if pilot.get('flight_plan') is None:
            continue
        elif pilot.get('flight_plan').get('flight_rules') == 'V':
            continue
        elif lat is None or lon is None or altitude is None or (ALTITUDE_FLOOR_FT is not None and altitude < ALTITUDE_FLOOR_FT):
            continue
        elif not is_inside_polygon(lat, lon, high_boundary if altitude >= HIGH_BOUNDARY_FLOOR_FT else low_boundary):
            continue
        pilots.append({
            'callsign': pilot.get('callsign'),
            'latitude': lat,
            'longitude': lon,
            'altitude': altitude,
            'altimeter': pilot.get('qnh_i_hg'),
            'ground_speed': pilot.get('groundspeed'),
            'heading': pilot.get('heading'),
            'departure': pilot.get('flight_plan', {}).get('departure'),
            'arrival': pilot.get('flight_plan', {}).get('arrival'),
            'route': pilot.get('flight_plan', {}).get('route'),
            'cruising_altitude': pilot.get('flight_plan', {}).get('altitude'),
            'vertical_speed': 0,
        })

    return batch_compute_vertical_speed(pilots)