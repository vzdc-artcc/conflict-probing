import unittest
from unittest.mock import Mock, patch

import conflict_probing
from core import flightplan_route, vatsim_data_fetch
from core.boundary import is_inside_polygon
from core.position_prediction import indicated_altitude, parse_cruising_altitude, predict_altitude

FIXES = {"WESTT": (38.0, -79.0), "EASTT": (38.0, -75.0), "NORTH": (40.0, -77.0)}
STEPS = 26


def aircraft(callsign, longitude, altitude, route="WESTT EASTT", latitude=38.0, **overrides):
    return {
        "callsign": callsign, "latitude": latitude, "longitude": longitude, "altitude": altitude,
        "altimeter": 29.92, "ground_speed": 480, "heading": 90, "departure": "", "arrival": "", "route": route,
        "cruising_altitude": "35000", "vertical_speed": 0,
    } | overrides


class ConflictProbeTests(unittest.TestCase):
    def probe(self, *traffic):
        with patch.object(conflict_probing, "fetch_vatsim_data", return_value=list(traffic)), \
                patch.object(flightplan_route, "get_lat_lon", side_effect=FIXES.get):
            alerts, non_alerts, _ = conflict_probing.get_aircraft_conflict_status()
        return {ac["callsign"]: ac for ac in alerts}, {ac["callsign"]: ac for ac in non_alerts}

    def test_head_on_traffic_is_red_wherever_it_falls_between_steps(self):
        for i in range(30):
            alerts, _ = self.probe(aircraft("A", -78 + i * 0.01, 35000, ground_speed=550),
                                   aircraft("B", -76, 35000, "EASTT WESTT", ground_speed=550))
            self.assertEqual(alerts["A"]["conflict_level"], "RED", i)
            self.assertEqual(alerts["A"]["conflicting_callsign"], "B")
            self.assertEqual(alerts["B"]["conflicting_callsign"], "A")

    def test_adjacent_flight_levels_do_not_alert(self):
        # FL340 and FL350 on a 30.40 altimeter, with small reporting errors
        alerts, non_alerts = self.probe(aircraft("A", -78, 34490, altimeter=30.40),
                                        aircraft("B", -76, 35460, "EASTT WESTT", altimeter=30.40))
        self.assertEqual(alerts, {})
        self.assertEqual(non_alerts["A"]["p_altitude"], 34000)
        self.assertEqual(non_alerts["A"]["altitude"], 34490)  # the reported altitude is passed through

    def test_off_route_distance_does_not_reduce_separation(self):
        alerts, _ = self.probe(aircraft("A", -78, 35000, latitude=38.13), aircraft("B", -77.9, 35000, latitude=37.87))
        # 16 NM apart now, so any conflict comes later, as both converge on EASTT
        self.assertGreater(alerts["A"]["conflict_time_minutes_ahead"], 5)

    def test_aircraft_fly_to_the_next_waypoint_not_along_their_heading(self):
        _, non_alerts = self.probe(aircraft("A", -78, 35000, heading=70))
        self.assertAlmostEqual(non_alerts["A"]["p_steps"][12]["latitude"], 38.0, delta=0.05)

    def test_unusual_filed_altitude_does_not_stop_the_probe(self):
        _, non_alerts = self.probe(aircraft("A", -78, 35000, cruising_altitude="VFR/085"),
                                   aircraft("B", -78, 20000, cruising_altitude=None, vertical_speed=200))
        self.assertEqual(set(non_alerts), {"A", "B"})

    def test_output_format(self):
        _, non_alerts = self.probe(aircraft("A", -78.9, 35000, ground_speed=300))
        self.assertNotIn("altimeter", non_alerts["A"])
        steps = non_alerts["A"]["p_steps"]
        self.assertEqual(len(steps), STEPS)
        self.assertEqual([step["mins"] for step in steps], [round(i * 0.8, 3) for i in range(STEPS)])

    def test_prediction_stops_when_a_descending_aircraft_lands(self):
        _, non_alerts = self.probe(aircraft("A", -78.9, 12000, ground_speed=200, vertical_speed=-1500))
        altitudes = [step["altitude"] for step in non_alerts["A"]["p_steps"]]
        self.assertTrue(all(altitude > 0 for altitude in altitudes if altitude is not None))
        self.assertIsNone(altitudes[-1])


class AltitudeTests(unittest.TestCase):
    def test_parse_cruising_altitude(self):
        for filed, expected in {"35000": 35000, "FL350": 35000, "F350": 35000, "350": 35000, "VFR/085": None,
                                "VFR": None, "": None, "0": None, None: None}.items():
            self.assertEqual(parse_cruising_altitude(filed), expected, filed)

    def test_indicated_altitude(self):
        self.assertAlmostEqual(indicated_altitude(34460, 30.38), 34000)
        self.assertEqual(indicated_altitude(12000, 30.38), 12000)  # below the flight levels
        self.assertEqual(indicated_altitude(34460, None), 34460)

    def test_climbs_level_off(self):
        self.assertEqual(predict_altitude(20000, 2000, 35000, 5), 30000)
        self.assertEqual(predict_altitude(20000, 2000, 35000, 10), 35000)
        self.assertEqual(predict_altitude(36200, 1000, 35000, 10), 37000)  # climbing above the filed altitude
        self.assertEqual(predict_altitude(38000, -1000, 35000, 1), 37000)


class BoundaryTests(unittest.TestCase):
    def test_concave_polygon(self):
        # a U shape, open to the north between longitudes -78 and -76
        polygon = [(40, -80), (40, -78), (37, -78), (37, -76), (40, -76), (40, -74), (35, -74), (35, -80)]
        for points in (polygon, polygon[::-1], polygon + polygon[:1]):
            for lat, lon, expected in ((39, -79, True), (39, -75, True), (36, -77, True), (39, -77, False),
                                       (37, -79, True), (37, -81, False), (41, -79, False), (34, -77, False)):
                self.assertEqual(is_inside_polygon(lat, lon, points), expected, (lat, lon))


class VatsimFetchTests(unittest.TestCase):
    BOUNDARIES = {"LOW": [(38, -78), (38, -76), (36, -77)], "HIGH": [(42, -78), (42, -76), (40, -77)]}

    def fetch(self, *pilots):
        response = Mock(json=Mock(return_value={"pilots": list(pilots)}))
        with patch.object(vatsim_data_fetch.requests, "get", return_value=response) as get, \
                patch.object(vatsim_data_fetch, "get_artcc_boundary", side_effect=lambda _, name: self.BOUNDARIES[name]), \
                patch.object(vatsim_data_fetch, "batch_compute_vertical_speed", side_effect=lambda pilots: pilots):
            return [pilot["callsign"] for pilot in vatsim_data_fetch.fetch_vatsim_data()], get

    def test_request_has_a_timeout(self):
        callsigns, get = self.fetch()
        self.assertEqual(callsigns, [])
        self.assertGreater(get.call_args.kwargs["timeout"], 0)

    @staticmethod
    def pilot(callsign, latitude, altitude, longitude=-77):
        return {"callsign": callsign, "latitude": latitude, "longitude": longitude, "altitude": altitude,
                "flight_plan": {"flight_rules": "I"}}

    def test_aircraft_below_fl180_are_ignored(self):
        callsigns, _ = self.fetch(self.pilot("LOW", 37.5, 17999), self.pilot("BELOW_HIGH", 41.5, 17999),
                                  self.pilot("HIGH", 41.5, 18000))
        self.assertEqual(callsigns, ["HIGH"])

    @patch.object(vatsim_data_fetch, "ALTITUDE_FLOOR_FT", 10000)  # the LOW boundary only matters with a lower floor
    def test_boundary_depends_on_altitude(self):
        callsigns, _ = self.fetch(
            self.pilot("LOW", 37.5, 17999), self.pilot("ABOVE_LOW", 37.5, 18000),
            self.pilot("HIGH", 41.5, 18000), self.pilot("BELOW_HIGH", 41.5, 17999),
            # in the polygon's bounding box, but outside the polygon
            self.pilot("CORNER", 36.1, 12000, longitude=-77.9),
        )
        self.assertEqual(callsigns, ["LOW", "HIGH"])


if __name__ == "__main__":
    unittest.main()
