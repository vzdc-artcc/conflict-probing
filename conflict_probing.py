import time

from config import PROBE_ARTCC
from core.conflicts import find_conflicts, group_by_aircraft
from core.explanation import add_conflicts, explain_flight
from core.flight import predict_flight
from core.vatsim_data_fetch import fetch_vatsim_data
from utils.faa import get_artcc_boundary


def get_aircraft_conflict_status(history=None, explanations=None):
    """Alerts, non-alerts and the time. history hides brief conflicts, and explanations is a dict to fill for /debug."""
    data = fetch_vatsim_data()
    boundaries = [get_artcc_boundary(PROBE_ARTCC, structure) for structure in ("LOW", "HIGH")]

    flights = []
    for ac in data:
        flight = predict_flight(ac, boundaries)
        if explanations is not None:
            explanations[flight.callsign] = explain_flight(flight)
        if flight.is_probed:
            flights.append(flight)

    found = shown = find_conflicts(flights)
    if history is not None:
        shown = history.stabilize(found, {ac['callsign']: ac for ac in data}, time.time())
    if explanations is not None:
        add_conflicts(explanations, found, shown, history.get_updates_seen() if history else {})

    alerts = group_by_aircraft(shown)
    in_conflict = {ac['callsign'] for ac in alerts}
    non_alerts = [flight.ac for flight in flights if flight.is_inside and flight.callsign not in in_conflict]
    return alerts, non_alerts, time.time()
