"""Learns how traffic moves from recorded events: python -m staging.build_model <event.json>...

An event has a frame every 15 seconds. The result has no callsigns.
{"fps": {id: [rules, departure, arrival, route, altitude, type, speed]},
 "frames": [[time, [[callsign, id, latitude, longitude, altitude, ground speed, heading, time], ...]], ...]}
"""
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

MODEL_FILE = Path(__file__).with_name("traffic_model.json")
MAX_FLIGHTS = 4000
MAX_PROFILES = 1500
FRAMES_PER_MINUTE = 4
VERTICAL_FPM = 400
RADIAL = re.compile(r"\b[A-Z]{3}\d{6}\b")  # a route that a controller amended starts at the aircraft


def learn(paths):
    flights, climbs, descents, starts, stops = [], [], [], [], {"climb": [], "descent": []}
    counts = defaultdict(int)
    for path in paths:
        event = json.loads(Path(path).read_text())
        tracks = defaultdict(list)
        for i, (_, aircraft) in enumerate(event["frames"]):
            for callsign, plan, _, _, altitude, speed, *_ in aircraft:
                if event["fps"][plan][0] != "V":
                    tracks[callsign].append((i, altitude, speed, plan))
        counts["hours"] += len(event["frames"]) / FRAMES_PER_MINUTE / 60

        for track in tracks.values():
            _, departure, arrival, route, altitude, kind, _ = event["fps"][track[0][3]]
            if len(track) < 24 or max(altitude for _, altitude, *_ in track) < 8000:
                continue
            counts["flights"] += 1
            counts["flight_hours"] += len(track) / FRAMES_PER_MINUTE / 60
            plans = [event["fps"][plan] for *_, plan in track]
            counts["reroutes"] += sum(a[3] != b[3] for a, b in zip(plans, plans[1:]))
            if altitude.isdigit() and not RADIAL.search(route or ""):
                flights.append([departure, arrival, route, int(altitude), kind])

            minutes = track[::FRAMES_PER_MINUTE]
            phases = []  # [phase, first minute, last minute]
            for i, (a, b) in enumerate(zip(minutes, minutes[1:])):
                rate = (b[1] - a[1]) * FRAMES_PER_MINUTE / max(1, b[0] - a[0])
                phase = "climb" if rate > VERTICAL_FPM else "descent" if rate < -VERTICAL_FPM else "level"
                if phases and phases[-1][0] == phase:
                    phases[-1][2] = i + 1
                else:
                    phases.append([phase, i, i + 1])
            for previous, (phase, start, end), following in zip(phases, phases[1:], phases[2:]):
                if phase == "level" and end - start >= 2 and previous[0] == following[0] != "level":
                    stops[previous[0]].append([round(minutes[start][1], -3), end - start])
            for phase, profiles in (("climb", climbs), ("descent", descents)):
                points = [[a[1], abs(b[1] - a[1]) * FRAMES_PER_MINUTE // max(1, b[0] - a[0]), a[2]]
                          for found, start, end in phases if found == phase
                          for a, b in zip(minutes[start:end], minutes[start + 1:end + 1])]
                if points:
                    counts[phase + "s"] += 1
                if len(points) >= 8 and max(points)[0] - min(points)[0] > 12000:
                    profiles.append([kind, sorted(points)])

    pick = lambda items, n: random.Random(1).sample(items, min(n, len(items)))
    return {
        "flights_per_hour": round(counts["flights"] / counts["hours"]),
        "reroutes_per_hour": round(counts["reroutes"] / counts["flight_hours"], 2),
        "stops_per_climb": round(len(stops["climb"]) / counts["climbs"], 2),
        "stops_per_descent": round(len(stops["descent"]) / counts["descents"], 2),
        "climb_stops": pick(stops["climb"], 500), "descent_stops": pick(stops["descent"], 500),
        "climbs": pick(climbs, MAX_PROFILES), "descents": pick(descents, MAX_PROFILES),
        "flights": pick(flights, MAX_FLIGHTS),
    }


if __name__ == "__main__":
    model = learn(sys.argv[1:])
    MODEL_FILE.write_text(json.dumps(model, separators=(",", ":")))
    print({key: value if isinstance(value, (int, float)) else len(value) for key, value in model.items()})
