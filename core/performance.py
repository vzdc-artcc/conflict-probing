"""The usual rate (fpm) and ground speed (knots) of each type by altitude, learned from recorded VATSIM traffic.

Speeds are only compared with each other, so wind doesn't matter.
"""
import json
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

# types without a curve are propeller aircraft if slower than this part of a jet's usual speed
PROPELLER_SPEED = 0.72


@lru_cache(maxsize=1)
def _load():
    return json.loads(Path(__file__).with_name("aircraft_performance.json").read_text())


def interpolate(values, altitude):
    altitudes = _load()["altitudes"]
    if altitude <= altitudes[0]:
        return values[0]
    if altitude >= altitudes[-1]:
        return values[-1]
    i = bisect_right(altitudes, altitude) - 1
    return values[i] + (values[i + 1] - values[i]) * (altitude - altitudes[i]) / (altitudes[i + 1] - altitudes[i])


def get_performance(aircraft_type, is_climb, altitude, ground_speed):
    """The name and curves of the type, or of JET or PROPELLER if it has none."""
    curves = _load()["climb" if is_climb else "descent"]
    name = (aircraft_type or "").upper()
    if name not in curves:
        usual = interpolate(curves["JET"]["speed"], altitude)
        name = "PROPELLER" if ground_speed < PROPELLER_SPEED * usual else "JET"
    return name, curves[name]
