import time
import unittest

from staging import run


class StagingTests(unittest.TestCase):
    def test_saved_traffic_plays_like_the_vatsim_feed(self):
        for file in run.TRAFFIC_DIR.glob("*.json.gz"):
            event = run.load(file)
            pilots = run.to_vatsim(event, 0, time.time())["pilots"]
            self.assertGreater(len(pilots), 50, file.name)
            self.assertTrue(all(pilot["callsign"].startswith("SIM") for pilot in pilots))
            self.assertTrue(all(pilot["flight_plan"]["altitude"].isdigit() for pilot in pilots))
