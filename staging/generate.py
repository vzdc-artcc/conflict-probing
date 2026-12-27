"""Makes random traffic that nobody separates: python -m staging.generate <out.json.gz> [--hours 3] [--density 1] [--seed 1]

Routes, climbs, descents, level-offs and reroutes are like in the recorded events, but never because of other traffic.
The output has the format that build_model reads.
"""
import argparse
import gzip
import json
import random
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.flightplan_route import route_to_lat_lon
from core.position_prediction import track_between_points
from core.star_descent import add_star_fixes, get_star
from staging.build_model import FRAMES_PER_MINUTE, MODEL_FILE
from utils.great_circle import great_circle_destination, haversine_distance

AREA = (31.0, 43.5, -86.0, -69.0)  # south, north, west, east
STEP_SECONDS = 60 / FRAMES_PER_MINUTE
# NM before the airport for every 1,000 ft where recorded descents start: 10th, 50th and 90th percentile
DESCENT_NM = (3.1, 4.5, 6.6)
# assumptions, as the recordings don't show these
FOLLOWS_STAR = 0.6  # descents that meet the altitudes of the STAR
AMENDED_STOP = 0.25  # level-offs that are in the flight plan; the others are temporary altitudes
FILED_REROUTE = 0.7  # directs that are in the flight plan
HEADINGS_PER_HOUR = 0.5


def is_in_area(latitude, longitude):
    return AREA[0] < latitude < AREA[1] and AREA[2] < longitude < AREA[3]


class Flight:
    def __init__(self, callsign, plan, model, rng, now):
        self.departure, self.arrival, self.route, self.cruise, self.kind = plan
        self.callsign, self.rng, self.model = callsign, rng, model
        self.filed_altitude = self.cruise
        points = route_to_lat_lon(f"{self.departure} {self.route} {self.arrival}")
        star = get_star(self.route, self.arrival)
        self.points = add_star_fixes(points, star[1], self.arrival) if star else points
        self.restrictions = {point["name"]: point for point in star[1]} if star and rng.random() < FOLLOWS_STAR else {}
        self.is_done = len(self.points) < 3
        if self.is_done:
            return

        self.climb, self.descent = (self._pick_profile(model[key]) for key in ("climbs", "descents"))
        low, median, high = DESCENT_NM
        self.descent_nm = min(max(rng.gauss(median, (high - low) / 2.56), 2.5), 9) * self.cruise / 1000 + 5
        self.speed_factor = rng.gauss(1, 0.03)
        self.stops = self._pick_stops("climb") + self._pick_stops("descent")
        self.level_until = self.heading_until = now
        self.heading = 0
        self.phase = "climb"

        first = self.points.pop(0)
        self.latitude, self.longitude, self.altitude = first["latitude"], first["longitude"], 1500
        if not is_in_area(self.latitude, self.longitude):
            self._enter()

    def _pick_profile(self, profiles):
        same = [points for kind, points in profiles if kind == self.kind]
        return self.rng.choice(same or [points for _, points in profiles])

    def _pick_stops(self, phase):
        """The level-offs of this climb or descent, as [altitude, minutes, phase]."""
        count, rate = 0, self.model[f"stops_per_{phase}"]
        while self.rng.random() < rate / (1 + rate):
            count += 1
        return [[*self.rng.choice(self.model[f"{phase}_stops"]), phase] for _ in range(count)]

    def _enter(self):
        """Fly to where the route enters the area, at the altitude that it has there."""
        while self.points:
            point = self.points[0]
            bearing = track_between_points(self.latitude, self.longitude, point["latitude"], point["longitude"])
            distance = haversine_distance(self.latitude, self.longitude, point["latitude"], point["longitude"])
            for nm in range(0, int(distance), 10):
                latitude, longitude = great_circle_destination(self.latitude, self.longitude, bearing, nm)
                if is_in_area(latitude, longitude):
                    self.latitude, self.longitude = latitude, longitude
                    remaining = self._get_remaining()
                    self.altitude, self.phase = self.cruise, "level"
                    if remaining < self.descent_nm:
                        self.altitude, self.phase = self.cruise * remaining / self.descent_nm, "descent"
                    return
            self.latitude, self.longitude = point["latitude"], point["longitude"]
            self.points.pop(0)
        self.is_done = True

    def _get_remaining(self):
        nm, latitude, longitude = 0, self.latitude, self.longitude
        for point in self.points:
            nm += haversine_distance(latitude, longitude, point["latitude"], point["longitude"])
            latitude, longitude = point["latitude"], point["longitude"]
        return nm

    @staticmethod
    def _interpolate(profile, altitude, column):
        altitudes = [point[0] for point in profile]
        i = min(max(bisect_right(altitudes, altitude) - 1, 0), len(profile) - 2)
        part = min(max((altitude - altitudes[i]) / max(1, altitudes[i + 1] - altitudes[i]), 0), 1)
        return profile[i][column] + (profile[i + 1][column] - profile[i][column]) * part

    def fly(self, now):
        minutes = STEP_SECONDS / 60
        profile = self.descent if self.phase == "descent" else self.climb
        self.ground_speed = max(90, self._interpolate(profile, self.altitude, 2) * self.speed_factor)
        self._change_altitude(now, minutes)
        self._move(now, self.ground_speed * minutes / 60)
        if self.phase == "descent" and self.altitude < 2000 or not is_in_area(self.latitude, self.longitude):
            self.is_done = True

    def _change_altitude(self, now, minutes):
        if self.phase != "descent" and self._get_remaining() < self.descent_nm:
            self.phase = "descent"
        if self.phase == "level" or now < self.level_until:
            return
        direction = -1 if self.phase == "descent" else 1
        change = self._interpolate(self.descent if direction < 0 else self.climb, self.altitude, 1) * minutes
        target = self.altitude + direction * change

        for stop in self.stops:
            if stop[2] == self.phase and direction * self.altitude < direction * stop[0] <= direction * target:
                self.stops.remove(stop)
                self.altitude, self.level_until = stop[0], now + timedelta(minutes=stop[1])
                if self.rng.random() < AMENDED_STOP:
                    self.filed_altitude = stop[0]
                return
        if direction < 0:
            nm, latitude, longitude = 0, self.latitude, self.longitude
            for i, point in enumerate(self.points):
                nm += haversine_distance(latitude, longitude, point["latitude"], point["longitude"])
                latitude, longitude = point["latitude"], point["longitude"]
                restriction = self.restrictions.get(point["name"])
                if not restriction:
                    continue
                if restriction["max_altitude"] is not None and self.altitude > restriction["max_altitude"]:
                    needed = (self.altitude - restriction["max_altitude"]) / max(nm, 0.5) * self.ground_speed / 60 * minutes
                    target = min(target, self.altitude - min(needed, 6000 * minutes))
                if restriction["min_altitude"] is not None:
                    target = max(target, min(self.altitude, restriction["min_altitude"]))
                    break
        elif target >= self.cruise:
            target, self.phase = self.cruise, "level"
            self.filed_altitude = self.cruise
        self.altitude = target

    def _move(self, now, nm):
        hours = STEP_SECONDS / 3600
        if now < self.heading_until:
            self.latitude, self.longitude = great_circle_destination(self.latitude, self.longitude, self.heading, nm)
            return
        if len(self.points) > 3 and self.rng.random() < self.model["reroutes_per_hour"] * hours:
            del self.points[:self.rng.randint(1, min(3, len(self.points) - 2))]
            if self.rng.random() < FILED_REROUTE:
                rest = self.route.split()
                name = self.points[0]["name"]
                self.route = " ".join([name] + (rest[rest.index(name) + 1:] if name in rest
                                                else [point["name"] for point in self.points[1:-1]]))
        while self.points:
            point = self.points[0]
            distance = haversine_distance(self.latitude, self.longitude, point["latitude"], point["longitude"])
            bearing = track_between_points(self.latitude, self.longitude, point["latitude"], point["longitude"])
            if nm < distance:
                break
            nm -= distance
            self.latitude, self.longitude = point["latitude"], point["longitude"]
            self.points.pop(0)
        else:
            self.is_done = True
            return
        self.heading = bearing
        if self.rng.random() < HEADINGS_PER_HOUR * hours:
            self.heading = (bearing + self.rng.choice((-1, 1)) * self.rng.uniform(15, 40)) % 360
            self.heading_until = now + timedelta(minutes=self.rng.uniform(2, 6))
        self.latitude, self.longitude = great_circle_destination(self.latitude, self.longitude, self.heading, nm)


def generate(hours=3, density=1.0, seed=1, start=None):
    """density 1 is as busy as the average recorded event."""
    model = json.loads(MODEL_FILE.read_text())
    rng = random.Random(seed)
    now = start or datetime(2026, 1, 1, tzinfo=timezone.utc)
    warm_up = 60 * FRAMES_PER_MINUTE  # until the area is full
    flights, plans, plan_ids, frames = [], {}, {}, []
    count = 0
    per_step = model["flights_per_hour"] * density / 60 / FRAMES_PER_MINUTE
    for step in range(warm_up + round(hours * 60 * FRAMES_PER_MINUTE)):
        now += timedelta(seconds=STEP_SECONDS)
        if rng.random() < per_step:
            count += 1
            flights.append(Flight(f"SIM{count}", rng.choice(model["flights"]), model, rng, now))
        for flight in flights:
            if not flight.is_done:
                flight.fly(now)
        flights = [flight for flight in flights if not flight.is_done]
        if step < warm_up:
            continue
        aircraft = []
        for flight in flights:
            plan = ("I", flight.departure, flight.arrival, flight.route, str(flight.filed_altitude), flight.kind, "")
            plan_id = plan_ids.setdefault((flight.callsign, plan), f"{flight.callsign}_{len(plan_ids)}")
            plans[plan_id] = plan
            aircraft.append([flight.callsign, plan_id, round(flight.latitude, 4), round(flight.longitude, 4),
                             round(flight.altitude), round(flight.ground_speed), round(flight.heading) % 360,
                             now.isoformat().replace("+00:00", "Z")])
        frames.append([now.strftime("%Y%m%d%H%M%S"), aircraft])
    return {"fps": plans, "frames": frames}


def write(event, path):
    # without a time in the gzip header, the same traffic gives the same file
    data = json.dumps(event, separators=(",", ":")).encode()
    Path(path).write_bytes(gzip.compress(data, mtime=0) if str(path).endswith(".gz") else data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out")
    parser.add_argument("--hours", type=float, default=3)
    parser.add_argument("--density", type=float, default=1)
    parser.add_argument("--seed", type=int, default=1)
    options = parser.parse_args()
    event = generate(options.hours, options.density, options.seed)
    write(event, options.out)
    frames = event["frames"]
    print(f"{len(frames)} frames, {sum(len(aircraft) for _, aircraft in frames) // len(frames)} aircraft at a time")
