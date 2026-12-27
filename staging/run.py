"""Runs the service with saved traffic instead of VATSIM: python -m staging.run [traffic] [--start 0] [--port 8000]

traffic is normal, busy, quiet, or the path of a file. It plays in real time and repeats, works offline once
data/navdata.db exists, and has its own caches.
"""
import argparse
import gzip
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import config

TRAFFIC_DIR = Path(__file__).with_name("traffic")
SECONDS_PER_FRAME = 15


def load(name_or_path):
    saved = TRAFFIC_DIR / f"{name_or_path}.json.gz"
    data = (saved if saved.exists() else Path(name_or_path)).read_bytes()
    return json.loads(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)


def to_vatsim(event, frame, now):
    """One frame in the format of the VATSIM feed. now is a Unix time."""
    updated = datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")
    pilots = []
    for callsign, plan_id, latitude, longitude, altitude, ground_speed, heading, *_ in event["frames"][frame][1]:
        rules, departure, arrival, route, cruise, kind, speed = event["fps"][plan_id]
        pilots.append({
            "callsign": callsign, "latitude": latitude, "longitude": longitude, "altitude": altitude,
            "groundspeed": ground_speed, "heading": heading, "qnh_i_hg": 29.92, "last_updated": updated,
            "flight_plan": {"flight_rules": rules, "departure": departure, "arrival": arrival, "route": route,
                            "altitude": cruise, "aircraft_short": kind, "cruise_tas": speed},
        })
    return {"pilots": pilots}


class Player:
    """Stands in for requests in core.vatsim_data_fetch."""

    def __init__(self, event, first_frame=0):
        self.event, self.first_frame, self.started = event, first_frame, time.time()

    def get(self, *_, **__):
        updates = int((time.time() - self.started) // SECONDS_PER_FRAME)
        self.data = to_vatsim(self.event, (self.first_frame + updates) % len(self.event["frames"]),
                              self.started + updates * SECONDS_PER_FRAME)
        return self

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("traffic", nargs="?", default="normal", help="normal, busy, quiet, or a file")
    parser.add_argument("--start", type=float, default=0, help="minutes into the traffic")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()

    # before the modules that import these
    config.DATA_CACHE_FILE = "data/staging_cache.json"
    config.VERTICAL_SPEED_CACHE_FILE = "data/staging_vertical_speed_data.json"
    config.DEBUG_FILE = "data/staging_debug.json"
    for file in (config.DATA_CACHE_FILE, config.DEBUG_FILE, config.VERTICAL_SPEED_CACHE_FILE):
        if os.path.exists(file):
            os.remove(file)

    import uvicorn
    import api
    from core import vatsim_data_fetch
    if os.path.exists(config.NAVDATA_DB_FILE):
        api.refresh_navdata = lambda: None
    vatsim_data_fetch.requests = Player(load(options.traffic), round(options.start * 60 / SECONDS_PER_FRAME))
    uvicorn.run(api.app, port=options.port)


if __name__ == "__main__":
    main()
