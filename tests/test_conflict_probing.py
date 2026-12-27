import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import conflict_probing
from core import boundary, conflicts, explanation, flightplan_route, star_descent, vatsim_data_fetch
from core.position_prediction import track_between_points
from core.boundary import is_inside_polygon
from core.conflict_history import ConflictHistory
from core.flight_simulation import set_crossing_times, simulate
from core.performance import get_performance, interpolate
from core.position_prediction import altitude_guess, indicated_altitude, parse_cruising_altitude
from utils import vertical_speed
from utils.great_circle import haversine_distance

FIXES = {"WESTT": (38.0, -79.0), "EASTT": (38.0, -75.0), "NORTH": (40.0, -77.0)}
STEPS = 26


def aircraft(callsign, longitude, altitude, route="WESTT EASTT", latitude=38.0, **overrides):
    return {
        "callsign": callsign, "latitude": latitude, "longitude": longitude, "altitude": altitude,
        "altimeter": 29.92, "ground_speed": 480, "heading": 90, "departure": "", "arrival": "", "route": route,
        "cruising_altitude": "35000", "vertical_speed": 0, "track": None, "previous_track": None,
        "is_inside": True,
    } | overrides


class ConflictProbeTests(unittest.TestCase):
    star = ({}, [])
    boundary = [(60.0, -120.0), (60.0, -40.0), (10.0, -40.0), (10.0, -120.0)]

    def probe(self, *traffic):
        self.explanations = {}
        with patch.object(conflict_probing, "fetch_vatsim_data", return_value=list(traffic)), \
                patch.object(conflict_probing, "get_artcc_boundary", return_value=self.boundary), \
                patch.object(star_descent, "get_star_points", return_value=self.star), \
                patch.object(star_descent, "get_lat_lon", side_effect=FIXES.get), \
                patch.object(star_descent, "get_current_procedure", side_effect=str), \
                patch.object(flightplan_route, "get_lat_lon", side_effect=FIXES.get):
            alerts, non_alerts, _ = conflict_probing.get_aircraft_conflict_status(explanations=self.explanations)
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

    def test_conflicts_outside_the_boundary_are_ignored(self):
        # they lose separation after 2.6 minutes, when A is at 77.56W and B is ahead. A minute is about 0.17 degrees
        def conflicts(east_edge):
            self.boundary = [(39.0, -80.0), (39.0, east_edge), (37.0, east_edge), (37.0, -80.0)]
            alerts, non_alerts = self.probe(aircraft("A", -78, 35000), aircraft("B", -77.9, 37000, vertical_speed=-400))
            self.assertEqual(set(alerts) | set(non_alerts), {"A", "B"})
            return set(alerts)

        self.assertEqual(conflicts(-76.0), {"A", "B"})
        # A is still inside, and then outside for less than a minute
        self.assertEqual(conflicts(-77.5), {"A", "B"})
        self.assertEqual(conflicts(-77.7), {"A", "B"})
        self.assertEqual(conflicts(-77.85), set())

    def test_conflicts_below_the_floor_are_ignored(self):
        def conflicts(altitude, altitude2):
            level = {"cruising_altitude": str(altitude2)}
            alerts, _ = self.probe(aircraft("A", -78, altitude, vertical_speed=-1500, cruising_altitude="10000"),
                                   aircraft("B", -77.9, altitude2, **level))
            return set(alerts)

        self.assertEqual(conflicts(24000, 18000), {"A", "B"})
        self.assertEqual(conflicts(24000, 15000), set())

    def test_conflicts_of_aircraft_that_are_not_inside_yet(self):
        # A flies east at about 0.17 degrees a minute and meets B head-on at 77W, after 5.9 minutes
        def probe(west_edge, east_edge=-76.5, b_inside=False):
            self.boundary = [(39.0, west_edge), (39.0, east_edge), (37.0, east_edge), (37.0, west_edge)]
            return self.probe(aircraft("A", -78, 35000, is_inside=False),
                              aircraft("B", -76, 35000, "EASTT WESTT", is_inside=b_inside))

        alerts, _ = probe(-77.4)
        self.assertEqual(set(alerts), {"A", "B"})
        self.assertAlmostEqual(alerts["A"]["conflict_time_minutes_ahead"], 5.6, delta=0.21)  # under 5 NM
        # it is in another ARTCC, and they aren't listed without a conflict
        self.assertEqual(probe(-75.9, -75), ({}, {}))
        self.assertEqual(probe(-81, -78.5), ({}, {}))

    def test_explanations(self):
        self.probe(aircraft("A", -78, 35000), aircraft("B", -76, 35000, "EASTT WESTT"),
                   aircraft("C", -78, 33000, cruising_altitude="33000"), aircraft("D", -78, 20000, vertical_speed=2000, cruising_altitude="25000"))
        a, c, d = (self.explanations[callsign] for callsign in "ACD")
        self.assertEqual((a["course"], a["star_use"], a["is_probed"], len(a["steps"])), ("ROUTE_TURNING", "NO_STAR", True, 23))
        self.assertEqual((a["steps"][1]["why"], a["steps"][1]["to"]), ("LEVEL", "EASTT"))
        self.assertEqual([(q["callsign"], q["state"], q["level"], q["altitude_diff"]) for q in a["conflicts"]], [("B", "SHOWN", "RED", 0)])
        self.assertLess(a["conflicts"][0]["nm"], 5)
        self.assertEqual((c["conflicts"], c["performance"]), ([], None))
        # D climbs to FL250, level from there; it passes no fix until EASTT
        stage, level = d["stages"]
        self.assertEqual((stage["why"], stage["start_altitude"], stage["end_altitude"], stage["fixes"]), ("CLIMB", 20000, 25000, ["WESTT", "EASTT"]))
        self.assertGreater(stage["end_ground_speed"], stage["start_ground_speed"])
        self.assertEqual((level["why"], level["start_mins"], level["average_rate"]), ("ASSIGNED", stage["end_mins"], 0))
        self.assertEqual((d["steps"][0]["why"], d["steps"][-1]["why"], d["performance"]), ("CLIMB", "ASSIGNED", "JET"))

    def test_explanation_of_one_aircraft_has_the_nearest_others(self):
        self.probe(aircraft("A", -78, 35000), aircraft("C", -78, 33000, cruising_altitude="33000"))
        with tempfile.TemporaryDirectory() as directory, patch.object(explanation, "DEBUG_FILE", directory + "/debug.json"):
            self.assertIsNone(explanation.get_explanation("A"))
            explanation.save(self.explanations)
            self.assertEqual(explanation.get_explanation(""), ["A", "C"])
            self.assertIsNone(explanation.get_explanation("X"))
            self.assertEqual([(q["callsign"], q["nm"], q["altitude_diff"]) for q in explanation.get_explanation("A")["nearest"]], [("C", 0, 2000)])

            self.probe(aircraft("A", -78, 35000), aircraft("B", -76, 35000, "EASTT WESTT"))
            explanation.save(self.explanations)
            other = explanation.get_explanation("A")["conflicts"][0]
            self.assertEqual((other["callsign"], other["steps"][0]["longitude"]), ("B", -76))

    def test_departure_that_climbs_into_traffic(self):
        # A reaches 24,000 ft after about 7 minutes, near B
        alerts, _ = self.probe(aircraft("A", -78, 10000, vertical_speed=2500, ground_speed=300, is_inside=False),
                               aircraft("B", -76.3, 24000, "EASTT WESTT", cruising_altitude="24000"))
        self.assertEqual(alerts["B"]["conflicting_callsign"], "A")
        self.assertEqual(alerts["B"]["confidence_reasons"], [{"callsign": "A", "reason": "CLIMBING_THROUGH"}])

    def test_aircraft_slow_down_in_a_descent(self):
        def distance(vertical_speed, altitude=29000, **overrides):
            _, non_alerts = self.probe(aircraft("A", -78.9, altitude, vertical_speed=vertical_speed,
                                                cruising_altitude="19000" if vertical_speed < 0 else "35000", **overrides))
            return non_alerts["A"]["p_steps"][10]["longitude"] + 78.9

        self.assertAlmostEqual(distance(-2000) / distance(0), 0.89, delta=0.04)  # 8 minutes, and 10,000 ft lower after 5
        self.assertGreater(distance(1500, altitude=20000), distance(0, altitude=20000))

    def test_every_conflict_of_an_aircraft_is_listed(self):
        alerts, _ = self.probe(aircraft("A", -78, 35000), aircraft("B", -77, 35000, "EASTT WESTT"),
                               aircraft("C", -76, 35000, "EASTT WESTT"), aircraft("D", -78, 25000, cruising_altitude="25000"))
        self.assertEqual([(c["conflicting_callsign"], c["conflict_level"]) for c in alerts["A"]["conflicts"]],
                         [("B", "RED"), ("C", "RED")])
        self.assertEqual([c["conflicting_callsign"] for c in alerts["C"]["conflicts"]], ["A"])
        self.assertNotIn("D", alerts)
        first, second = alerts["A"]["conflicts"]
        self.assertLess(first["conflict_time_minutes_ahead"], second["conflict_time_minutes_ahead"])
        self.assertLess(first["p_longitude"], second["p_longitude"])  # each has the position at its own time
        for key, value in first.items():
            self.assertEqual(alerts["A"][key], value, key)
        json.dumps(alerts)

    def test_off_route_distance_does_not_reduce_separation(self):
        alerts, _ = self.probe(aircraft("A", -78, 35000, latitude=38.13), aircraft("B", -77.9, 35000, latitude=37.87))
        # 16 NM apart now, so any conflict comes later, as both converge on EASTT
        self.assertGreater(alerts["A"]["conflict_time_minutes_ahead"], 5)

    def test_aircraft_fly_to_the_next_waypoint_not_along_their_heading(self):
        _, non_alerts = self.probe(aircraft("A", -78, 35000, heading=70))
        self.assertAlmostEqual(non_alerts["A"]["p_steps"][12]["latitude"], 38.0, delta=0.05)

    def test_unusual_filed_altitude_does_not_stop_the_probe(self):
        _, non_alerts = self.probe(aircraft("A", -78, 35000, cruising_altitude="VFR/085"),
                                   aircraft("B", -78, 20000, cruising_altitude=None, vertical_speed=-200))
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

    def test_descent_to_an_assigned_altitude_does_not_reach_traffic_below(self):
        def below():
            return aircraft("B", -76, 31000, "EASTT WESTT")

        alerts, _ = self.probe(aircraft("A", -78, 37000, vertical_speed=-1000, cruising_altitude="33000"), below())
        self.assertEqual(alerts, {})
        alerts, _ = self.probe(aircraft("A", -78, 37000, vertical_speed=-1000, cruising_altitude="37000"), below())
        self.assertEqual(alerts["A"]["confidence"], "MAYBE")
        self.assertEqual(alerts["B"]["confidence_reasons"], [{"callsign": "A", "reason": "UNKNOWN_DESCENT"}])

    def test_conflicts_between_known_altitudes_are_firm(self):
        alerts, _ = self.probe(aircraft("A", -78, 35000), aircraft("B", -76, 35000, "EASTT WESTT"))
        self.assertGreater(alerts["A"]["conflict_time_minutes_ahead"], 3)
        self.assertEqual((alerts["A"]["confidence"], alerts["A"]["confidence_reasons"]), ("FIRM", []))

    def test_climb_through_traffic_is_maybe_unless_it_is_close(self):
        for longitude, confidence in ((-76, "MAYBE"), (-77.7, "FIRM")):
            alerts, _ = self.probe(aircraft("A", -78, 24000, vertical_speed=800),
                                   aircraft("B", longitude, 29000 if confidence == "MAYBE" else 25000, "EASTT WESTT"))
            self.assertEqual(alerts["A"]["confidence"], confidence)

    def test_confidence_does_not_change_while_a_conflict_continues(self):
        # YELLOW starts within 3 minutes and becomes RED after it: the RED one must not be hidden as a maybe
        alerts, _ = self.probe(aircraft("A", -78, 24600, vertical_speed=200, cruising_altitude="25000"),
                               aircraft("B", -78, 25500, latitude=38.14))
        self.assertGreater(alerts["A"]["conflict_time_minutes_ahead"], 3)
        self.assertEqual((alerts["A"]["conflict_level"], alerts["A"]["confidence"]), ("RED", "FIRM"))

    def test_firm_conflict_is_kept_over_a_more_severe_maybe(self):
        found = {}
        a, b, c = (Mock(callsign=callsign, ac={"callsign": callsign}) for callsign in "ABC")
        maybe = [{"callsign": "B", "reason": "UNKNOWN_DESCENT"}]
        for other, severity, mins, reasons in ((b, 2, 4, maybe), (c, 1, 6, []), (b, 2, 8, maybe)):
            step = {"mins": mins, "latitude": 38, "longitude": -77, "altitude": 35000}
            conflicts._add_conflict(found, a, other, step, step, severity, reasons)
        ac, = conflicts.group_by_aircraft(found)
        self.assertEqual(ac["conflicting_callsign"], "C")
        self.assertEqual([(c["conflicting_callsign"], c["conflict_time_minutes_ahead"]) for c in ac["conflicts"]],
                         [("C", 6), ("B", 4)])

    def test_steady_track_off_the_route_is_a_heading(self):
        _, non_alerts = self.probe(aircraft("A", -78, 35000, track=45, previous_track=46))
        ac = non_alerts["A"]
        self.assertTrue(ac["on_heading"])
        self.assertEqual(ac["current_route_segment"][1]["name"], "HDG 045")
        self.assertGreater(ac["p_steps"][5]["latitude"], 38.3)
        self.assertEqual([step["latitude"] is None for step in ac["p_steps"][5:7]], [False, True])  # 4 minutes
        json.dumps(ac)

    def test_turning_or_new_aircraft_stay_on_the_route(self):
        for tracks in ({"track": 45, "previous_track": 80}, {"track": 45}, {"track": 80, "previous_track": 80}):
            _, non_alerts = self.probe(aircraft("A", -78, 35000, **tracks))
            self.assertFalse(non_alerts["A"]["on_heading"])
            self.assertEqual(non_alerts["A"]["current_route_segment"][1]["name"], "EASTT")

    def test_track_toward_a_later_fix_is_a_direct_to(self):
        # straight at NORTH, which is after EASTT on the route
        _, non_alerts = self.probe(aircraft("A", -78, 35000, "WESTT EASTT NORTH", track=21, previous_track=21))
        self.assertFalse(non_alerts["A"]["on_heading"])
        self.assertEqual(non_alerts["A"]["current_route_segment"][1]["name"], "NORTH")

    def test_aircraft_far_from_the_route_are_kept_on_their_track(self):
        # just seen, or turning: only for a minute
        for tracks in ({}, {"track": 90, "previous_track": 50}):
            _, non_alerts = self.probe(aircraft("A", -78, 35000, latitude=39, heading=90, **tracks))
            self.assertTrue(non_alerts["A"]["on_heading"])
            self.assertEqual(non_alerts["A"]["current_route_segment"][1]["name"], "HDG 090")
            self.assertEqual([step["latitude"] is None for step in non_alerts["A"]["p_steps"][:3]], [False, False, True])
        _, non_alerts = self.probe(aircraft("A", -78, 35000, latitude=39, track=200, previous_track=200))
        self.assertTrue(non_alerts["A"]["on_heading"])

    def test_stopped_aircraft_off_the_route_are_predicted(self):
        for i in range(50):
            _, non_alerts = self.probe(aircraft("A", -78 + i * 0.013, 35000, latitude=39 + i * 0.007, heading=i * 7, ground_speed=0))
            self.assertIsNotNone(non_alerts["A"]["p_steps"][0]["latitude"], i)

    def test_deviation_from_the_route(self):
        for latitude, nm in ((38.1, 6), (38.5, 30)):
            _, non_alerts = self.probe(aircraft("A", -77, 35000, latitude=latitude, track=0, previous_track=0))
            deviation = non_alerts["A"]["route_deviation"]
            self.assertAlmostEqual(deviation["nm"], nm, delta=1.5)  # a great circle is slightly north of the parallel
            self.assertAlmostEqual(deviation["longitude"], -77, delta=0.05)
            self.assertEqual(deviation["next_waypoint"]["name"], "EASTT")
            json.dumps(deviation)
        # nearest to a part of the route that wasn't decoded
        for route in ("WESTT UNKNO EASTT", "WESTT Q999 EASTT"):
            with patch.object(flightplan_route, "deconstruct_awy", return_value=[]):
                _, non_alerts = self.probe(
                    aircraft("A", -77, 35000, route, latitude=38.5, track=0, previous_track=0))
            self.assertTrue(non_alerts["A"]["on_heading"])
            self.assertIsNone(non_alerts["A"]["route_deviation"])
        # not on a heading, and too far to know the route
        self.assertIsNone(self.probe(aircraft("A", -77, 35000, latitude=38.1))[1]["A"]["route_deviation"])
        self.assertIsNone(self.probe(aircraft("A", -77, 35000, latitude=39.5))[1]["A"]["route_deviation"])

    def test_turn_toward_a_passed_fix_is_not_a_direct_to(self):
        # far off its route from WESTT to EASTT, and pointing back at WESTT
        track = track_between_points(39, -77, 38, -79)
        _, non_alerts = self.probe(aircraft("A", -77, 35000, latitude=39, track=track, previous_track=track))
        self.assertTrue(non_alerts["A"]["on_heading"])

    def test_conflict_on_a_heading_is_maybe_after_three_minutes(self):
        for distance, confidence in ((1.0, "MAYBE"), (0.4, "FIRM")):
            alerts, _ = self.probe(aircraft("A", -78, 35000, latitude=38.0, track=0, previous_track=0),
                                   aircraft("B", -78, 35000, latitude=38.0 + distance, track=180, previous_track=180))
            self.assertEqual(alerts["A"]["confidence"], confidence, distance)
        self.assertEqual(alerts["A"]["confidence_reasons"], [])

    def test_descent_follows_the_star(self):
        self.star = ({"WESTT": [{"name": "WESTT", "min_altitude": None, "max_altitude": None},
                                {"name": "MIDDD", "min_altitude": 30000, "max_altitude": 32000}]},
                     [{"name": "MIDDD", "min_altitude": 30000, "max_altitude": 32000},
                      {"name": "EASTT", "min_altitude": None, "max_altitude": 24000}])
        with patch.dict(FIXES, {"MIDDD": (38.0, -77.0), "KDFW": (38.0, -74.0)}):
            def descend(**overrides):
                ac = aircraft("A", -78.5, 35000, "WESTT STARR2", arrival="KDFW", **{"vertical_speed": -1500, **overrides})
                _, non_alerts = self.probe(ac)
                return non_alerts["A"]

            ac = descend()
            self.assertEqual(ac["star_descent"]["star"], "STARR2")
            self.assertEqual([(c["name"], c["min_altitude"], c["max_altitude"]) for c in ac["star_descent"]["crossings"]],
                             [("MIDDD", 30000, 32000), ("EASTT", None, 24000)])
            altitudes = {step["mins"]: step["altitude"] for step in ac["p_steps"]}
            self.assertAlmostEqual(altitudes[1.6], 32600, delta=200)
            self.assertEqual(altitudes[8.0], 30000)  # level until MIDDD, 8.9 minutes away
            self.assertLess(altitudes[12.0], 26000)
            # 8.9 minutes away at the current speed, but it slows down
            self.assertGreater(ac["star_descent"]["crossings"][0]["mins"], 8.9)

            self.assertIsNone(descend(cruising_altitude="33000")["star_descent"])  # the hard altitude is first
            self.assertIsNone(descend(vertical_speed=0)["star_descent"])  # level stays level

    def test_a_few_feet_above_the_assigned_altitude_is_not_a_clearance(self):
        points = [{"name": "WESTT", "min_altitude": None, "max_altitude": None},
                  {"name": "MIDDD", "min_altitude": None, "max_altitude": 24000}]
        self.star = ({"WESTT": points}, [])
        with patch.dict(FIXES, {"MIDDD": (38.0, -77.0), "KDFW": (38.0, -74.0)}):
            def probe(altitude, assigned="35000", **overrides):
                alerts, non_alerts = self.probe(
                    aircraft("A", -78.5, altitude, "WESTT MIDDD STARR2", arrival="KDFW", cruising_altitude=assigned, **overrides),
                    aircraft("B", -75.9, 27000, "EASTT WESTT", cruising_altitude="27000"))
                return alerts.get("A"), {**alerts, **non_alerts}["A"]

            # level: the descent of the what-if follows the STAR
            times = [probe(altitude)[0]["conflict_time_minutes_ahead"] for altitude in (34960, 35000, 35040, 35200)]
            self.assertEqual(times, times[:1] * 4)
            # it is about to reach the altitude it was cleared to
            ac = probe(33200, "33000", vertical_speed=-1500)[1]
            self.assertIsNone(ac["star_descent"])
            self.assertEqual(ac["p_steps"][-1]["altitude"], 33000)

    def test_star_restriction_prevents_a_false_conflict(self):
        # A would descend through B at 26,000 ft after 6 minutes, but has to stay at 30,000 ft until MIDDD
        points = [{"name": "WESTT", "min_altitude": None, "max_altitude": None},
                  {"name": "MIDDD", "min_altitude": 30000, "max_altitude": 32000}]
        with patch.dict(FIXES, {"MIDDD": (38.0, -77.0), "KDFW": (38.0, -74.0)}):
            for star, conflicting in ((({}, []), {"A", "B"}), (({"WESTT": points}, []), set())):
                self.star = star
                alerts, _ = self.probe(
                    aircraft("A", -78.5, 35000, "WESTT MIDDD STARR2", arrival="KDFW", vertical_speed=-1500),
                    aircraft("B", -76.47, 26000, "EASTT WESTT", cruising_altitude="26000"))
                self.assertEqual(set(alerts), conflicting)

    def test_level_aircraft_that_has_to_start_down_is_maybe(self):
        # A needs to be at 24,000 ft at MIDDD, 8.9 minutes away, so it starts down within 4.1 minutes
        def probe(b_longitude, restriction):
            self.star = ({"WESTT": [{"name": "WESTT", "min_altitude": None, "max_altitude": None},
                                    {"name": "MIDDD", "min_altitude": None, "max_altitude": restriction}]}, [])
            with patch.dict(FIXES, {"MIDDD": (38.0, -77.0), "KDFW": (38.0, -74.0)}):
                alerts, _ = self.probe(aircraft("A", -78.5, 35000, "WESTT MIDDD STARR2", arrival="KDFW"),
                                       aircraft("B", b_longitude, 35000, "EASTT WESTT"))
            self.assertEqual(alerts["A"]["p_altitude"], 35000)  # still predicted level
            self.assertIsNone(alerts["A"]["star_descent"])
            return alerts["A"]["confidence"], alerts["A"]["confidence_reasons"]

        reasons = [{"callsign": "A", "reason": "STAR_DESCENT_DUE"}]
        self.assertEqual(probe(-76.0, 24000), ("MAYBE", reasons))  # after 6.6 minutes
        self.assertEqual(probe(-76.9, 24000), ("FIRM", []))  # after 4, before it starts down
        self.assertEqual(probe(-77.8, 10000), ("FIRM", []))  # already due, but sooner than 3 minutes
        self.assertEqual(probe(-76.0, 35000), ("FIRM", []))
        self.assertEqual(probe(-76.0, None), ("FIRM", []))

    def test_level_aircraft_near_its_descent_is_also_checked_descending(self):
        # A is 118 NM from KDFW, so it would usually start down now, and B is below it
        def probe(b_altitude=31000, a_longitude=-76.5, **overrides):
            with patch.dict(FIXES, {"KDFW": (38.0, -74.0)}):
                return self.probe(aircraft("A", a_longitude, 35000, "WESTT EASTT", arrival="KDFW", **overrides),
                                  aircraft("B", a_longitude + 0.2, b_altitude, "WESTT EASTT", cruising_altitude=str(b_altitude)))

        alerts, _ = probe()
        self.assertEqual(set(alerts), {"A", "B"})
        self.assertEqual(alerts["A"]["confidence"], "MAYBE")
        self.assertEqual(alerts["A"]["confidence_reasons"], [{"callsign": "A", "reason": "COULD_DESCEND"}])
        self.assertEqual(alerts["B"]["confidence_reasons"], alerts["A"]["confidence_reasons"])
        # it is still predicted level, and only this conflict has the descent
        self.assertEqual({step["altitude"] for step in alerts["A"]["p_steps"]} - {None}, {35000})
        self.assertLess(alerts["A"]["conflicts"][0]["p_steps"][-1]["altitude"], 31000)
        self.assertNotIn("p_steps", alerts["B"]["conflicts"][0])
        conflict = self.explanations["B"]["conflicts"][0]
        self.assertIsNone(conflict["own_steps"])
        self.assertLess(conflict["steps"][-1]["altitude"], 31000)

        self.assertEqual(probe(cruising_altitude="33000")[0], {})  # a hard altitude above B is where it stops
        self.assertEqual(probe(a_longitude=-78.9)[0], {})  # too far from the arrival
        self.assertEqual(probe(track=0, previous_track=0)[0], {})  # on a heading

    def test_level_aircraft_below_its_assigned_altitude_is_also_checked_climbing(self):
        for assigned, conflicting in (("35000", {"A", "B"}), ("29000", set()), ("31000", set())):
            alerts, _ = self.probe(aircraft("A", -78, 29000, cruising_altitude=assigned),
                                   aircraft("B", -77.8, 32000, cruising_altitude="32000"))
            self.assertEqual(set(alerts), conflicting, assigned)
            for ac in alerts.values():
                self.assertEqual(ac["confidence_reasons"], [{"callsign": "A", "reason": "COULD_CLIMB"}])


def fly(altitude, vertical_speed, assigned=None, crossings=(), aircraft_type=None, ground_speed=480):
    """20 minutes to the east, in steps of 0.2 minutes."""
    ac = aircraft("A", -80, altitude, vertical_speed=vertical_speed, aircraft_type=aircraft_type, ground_speed=ground_speed)
    return simulate(ac, [{"name": "FAR", "latitude": 38.0, "longitude": -70.0}], altitude, assigned, list(crossings),
                    [round(i * 0.2, 3) for i in range(101)])


class StarDescentTests(unittest.TestCase):
    def test_descends_faster_to_meet_a_crossing(self):
        steps = fly(35000, -500, crossings=[{"name": "MIDDD", "nm": 60, "mins": 7.5, "min_altitude": None, "max_altitude": 20000}])
        flown = [step["altitude"] for step in steps if haversine_distance(38, -80, 38, step["longitude"]) <= 60.5]
        self.assertAlmostEqual(flown[-1], 20000, delta=400)
        self.assertIn("STAR_STEEP", [step["why"] for step in steps])

    def test_crosses_too_high_rather_than_diving_to_a_near_crossing(self):
        for nm in (0.1, 1, 3, 10):
            steps = fly(30000, -1500, ground_speed=450,
                        crossings=[{"name": "NEARR", "nm": nm, "mins": nm / 7.5, "min_altitude": None, "max_altitude": 24000}])
            self.assertGreater(len(steps), 50, nm)
            self.assertGreaterEqual(min(step["vertical_speed"] for step in steps), -6000, nm)

    def test_steep_descent_stops_at_the_crossing_altitude(self):
        steps = fly(24500, -500, crossings=[{"name": "NEARR", "nm": 3, "mins": 0.4, "min_altitude": None, "max_altitude": 24000}])
        self.assertEqual(steps[0]["why"], "STAR_STEEP")
        self.assertGreaterEqual(min(step["altitude"] for step in steps if step["nm"] <= 3), 24000)

    def test_stays_above_the_minimum_of_a_later_crossing(self):
        steps = fly(35000, -3000, crossings=[
            {"name": "FIRST", "nm": 50, "mins": 6.25, "min_altitude": None, "max_altitude": 30000},
            {"name": "LATER", "nm": 80, "mins": 10, "min_altitude": 27000, "max_altitude": 27000}])
        self.assertEqual(min(step["altitude"] for step in steps if step["nm"] < 80), 27000)
        self.assertIn(("STAR_LEVEL", "LATER"), [(step["why"], step["crossing"]) for step in steps])

    def test_slightly_below_a_minimum_is_level_until_the_crossing(self):
        steps = fly(22800, -500, crossings=[{"name": "MIDDD", "nm": 60, "mins": 7.5, "min_altitude": 23000, "max_altitude": None}])
        self.assertEqual((steps[10]["altitude"], steps[10]["why"]), (22800, "STAR_LEVEL"))
        self.assertEqual(steps[-1]["why"], "DESCENT")  # after it

    def test_descent_well_below_a_minimum_continues(self):
        steps = fly(23000, -2000, crossings=[{"name": "MIDDD", "nm": 60, "mins": 7.5, "min_altitude": 24000, "max_altitude": None}])
        self.assertEqual({step["why"] for step in steps}, {"DESCENT"})

    def test_star_fixes_end_the_route_in_order(self):
        def add(route, star, arrival="KDFW"):
            points = {name: {"name": name, "latitude": 38.0, "longitude": -80.0 + i} for i, name in enumerate("ABCDE")}
            points["KDFW"] = {"name": "KDFW", "latitude": 38.0, "longitude": -70.0}
            with patch.object(star_descent, "get_lat_lon", side_effect=lambda name: name in points and (
                    points[name]["latitude"], points[name]["longitude"]) or None):
                added = star_descent.add_star_fixes([points[name] for name in route], [{"name": name} for name in star], arrival)
            return [waypoint["name"] for waypoint in added]

        self.assertEqual(add(["A", "B", "KDFW"], "BCD"), ["A", "B", "C", "D", "KDFW"])
        self.assertEqual(add(["A", "B", "KDFW"], "BCDD"), ["A", "B", "C", "D", "KDFW"])  # ends in a hold
        self.assertEqual(add(["A", "B", "KDFW"], ["B", "C", "KDFW"]), ["A", "B", "C", "KDFW"])
        self.assertEqual(add(["A", "B", "D", "KDFW"], "BCDE"), ["A", "B", "C", "D", "E", "KDFW"])  # C is only in the CIFP
        self.assertEqual(add(["A", "B", "C"], "BCD", "05C"), ["A", "B", "C", "D"])  # unknown airport
        self.assertEqual(add(["A", "KDFW"], "XCD"), ["A", "C", "D", "KDFW"])  # unknown entry

    def test_crossing_times_are_at_the_predicted_speeds(self):
        crossings = [{"nm": 60, "mins": 7.5}, {"nm": 1000, "mins": 125}]
        set_crossing_times(crossings, fly(28000, -2000))
        self.assertGreater(crossings[0]["mins"], 7.5)
        self.assertEqual(crossings[1]["mins"], 125)  # after the prediction ends

    def test_star_from_the_route(self):
        point = lambda name: {"name": name, "min_altitude": None, "max_altitude": None}
        points = ({"AAAAA": [point("AAAAA"), point("BBBBB"), point("CCCCC")]}, [point("CCCCC"), point("DDDDD")])
        with patch.object(star_descent, "get_star_points", return_value=points):
            for route, expected in (("X AAAAA STARR2", "ABCD"), ("X AAAAA STARR2 KIAD", "ABCD"),
                                    ("X BBBBB STARR2", "BCD"), ("X CCCCC STARR2", "CD")):
                star, found = star_descent.get_star(route, "KIAD")
                self.assertEqual((star, "".join(p["name"][0] for p in found)), ("STARR2", expected))
            for route in ("X ZZZZZ STARR2", "X AAAAA", "STARR2", "", None):
                self.assertIsNone(star_descent.get_star(route, "KIAD"))


class RouteTests(unittest.TestCase):
    def test_star_expands_when_the_route_repeats_the_arrival(self):
        fixes = {name: (38.0, -77.0 + i) for i, name in enumerate(("KMIA", "PNUTS", "CLEWS", "KDFW"))}
        with patch.object(flightplan_route, "get_lat_lon", side_effect=fixes.get), \
                patch.object(flightplan_route, "deconstruct_procedure",
                             side_effect=lambda _, transition: ["CLEWS"] if transition == "PNUTS" else []):
            for route in ("KMIA PNUTS WHINY4 KDFW", "KMIA PNUTS WHINY4 KDFW KDFW", "KMIA KMIA PNUTS DCT PNUTS WHINY4 KDFW"):
                names = [point["name"] for point in flightplan_route.route_to_lat_lon(route)]
                self.assertEqual(names, ["KMIA", "PNUTS", "CLEWS", "KDFW"], route)


class ConflictHistoryTests(unittest.TestCase):
    def setUp(self):
        self.history = ConflictHistory()
        self.now = 0
        self.aircraft = {}
        self.refresh()  # the first update is different

    def refresh(self, minutes=None, level="YELLOW", new_data=True, seconds=15, callsigns=("A", "B", "C")):
        """The minutes until the conflict of A and B in the output, or None."""
        self.now += seconds
        if new_data:
            self.aircraft = {callsign: {"callsign": callsign, "latitude": self.now, "longitude": 0} for callsign in callsigns}
        conflicts = {}
        if minutes is not None:
            for key in (("A", "B"), ("B", "A")):
                conflicts[key] = {"priority": (True, 1), "ac": self.aircraft[key[0]],
                                  "conflict": {"conflict_level": level, "conflict_time_minutes_ahead": minutes}}
        shown = self.history.stabilize(conflicts, self.aircraft, self.now)
        self.assertIn(set(shown), (set(), {("A", "B"), ("B", "A")}))
        for key, info in shown.items():
            self.assertIs(info["ac"], self.aircraft[key[0]])
        return shown[("A", "B")]["conflict"]["conflict_time_minutes_ahead"] if shown else None

    def test_only_shown_when_confirmed(self):
        self.assertEqual([self.refresh(minutes) for minutes in (8, None, None, 8, None, 7.5)],
                         [None, None, None, None, None, 7.5])

    def test_the_same_data_does_not_confirm(self):
        self.assertIsNone(self.refresh(8))
        self.assertIsNone(self.refresh(8, new_data=False))
        self.assertEqual(self.refresh(8), 8)

    def test_near_red_is_shown_at_once(self):
        for minutes, level, shown in ((2.8, "YELLOW", None), (3, "RED", None), (2.8, "RED", 2.8)):
            self.setUp()
            self.assertEqual(self.refresh(minutes, level), shown)

    def test_kept_while_missing_for_a_moment(self):
        self.refresh(8)
        self.assertEqual([self.refresh(minutes) for minutes in (8, None, None, None, None)], [8, 7.75, 7.5, 7.25, None])
        self.assertIsNone(self.refresh(8))  # it has to be confirmed again

    def test_not_kept_without_the_aircraft(self):
        self.refresh(8)
        self.refresh(8)
        self.assertIsNone(self.refresh(callsigns=("A", "C")))
        self.assertEqual(set(self.history.pairs), set())

    def test_first_update_after_a_gap_shows_everything_but_keeps_nothing(self):
        self.assertEqual(self.refresh(8, seconds=600), 8)
        self.assertEqual(self.refresh(8, new_data=False), 8)  # not new, so it can't be confirmed yet
        self.assertIsNone(self.refresh())


class VerticalSpeedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(vertical_speed, "VERTICAL_SPEED_CACHE_FILE", str(Path(folder.name) / "vs.json"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.start = time.time() - 120

    def refresh(self, seconds, altitude, assigned="35000"):
        # VATSIM sends 7 decimals
        updated = datetime.fromtimestamp(self.start + seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"
        ac = {"callsign": "A", "altitude": altitude, "altimeter": 29.92, "cruising_altitude": assigned,
              "last_updated": updated}
        vertical_speed.batch_compute_vertical_speed([ac])
        self.assertNotIn("last_updated", ac)
        return ac

    def test_uses_the_time_between_vatsim_updates(self):
        self.assertEqual(self.refresh(0, 30000)["vertical_speed"], 0)
        self.assertAlmostEqual(self.refresh(15, 29500)["vertical_speed"], -2000, delta=1)
        # the same VATSIM data again
        self.assertAlmostEqual(self.refresh(15, 29500)["vertical_speed"], -2000, delta=1)
        self.assertAlmostEqual(self.refresh(30, 29000)["vertical_speed"], -2000, delta=1)
        self.assertEqual(self.refresh(45, 29000)["vertical_speed"], 0)

    def test_above_assigned_altitude_needs_two_updates(self):
        flags = [self.refresh(seconds, altitude, "23000")["above_assigned_altitude"]
                 for seconds, altitude in ((0, 23500), (15, 24000), (15, 24000), (30, 24500), (45, 24500))]
        self.assertEqual(flags, [False, False, False, True, False])

    def test_track_over_the_ground(self):
        def refresh(seconds, latitude, longitude):
            ac = {"callsign": "T", "altitude": 30000, "latitude": latitude, "longitude": longitude,
                  "last_updated": datetime.fromtimestamp(self.start + seconds, timezone.utc).isoformat()}
            vertical_speed.batch_compute_vertical_speed([ac])
            return ac["track"], ac["previous_track"]

        self.assertEqual(refresh(0, 38, -77), (None, None))
        self.assertEqual(refresh(15, 38.03, -77), (0, None))
        self.assertEqual(refresh(15, 38.03, -77), (0, None))
        track, previous = refresh(30, 38.03, -76.96)
        self.assertAlmostEqual(track, 90, delta=0.1)
        self.assertEqual(previous, 0)
        self.assertEqual(refresh(45, 38.03, -76.96)[0], None)  # it hasn't moved

    def test_reads_history_written_by_an_older_version(self):
        Path(vertical_speed.VERTICAL_SPEED_CACHE_FILE).write_text(
            json.dumps({"A": {"altitude": 30000, "timestamp": self.start}}))
        self.assertEqual(self.refresh(0, 30000)["vertical_speed"], 0)
        self.assertAlmostEqual(self.refresh(15, 30500)["vertical_speed"], 2000, delta=1)


class AltitudeTests(unittest.TestCase):
    def test_parse_cruising_altitude(self):
        for filed, expected in {"35000": 35000, "FL350": 35000, "F350": 35000, "350": 35000, "VFR/085": None,
                                "VFR": None, "": None, "0": None, None: None}.items():
            self.assertEqual(parse_cruising_altitude(filed), expected, filed)

    def test_indicated_altitude(self):
        self.assertAlmostEqual(indicated_altitude(34460, 30.38), 34000)
        self.assertEqual(indicated_altitude(12000, 30.38), 12000)  # below the flight levels
        self.assertEqual(indicated_altitude(34460, None), 34460)

        self.assertAlmostEqual(indicated_altitude(12000, 30.38, is_climbing=True), 11540)

    def test_climbs_level_off(self):
        steps = fly(20000, 2000, 35000)
        rates = [step["vertical_speed"] for step in steps if step["why"] == "CLIMB"]
        self.assertGreater(rates[0], rates[-1])  # slower as it gets higher
        self.assertEqual((steps[-1]["altitude"], steps[-1]["why"]), (35000, "ASSIGNED"))
        self.assertEqual(fly(35200, 1000, 35000)[-1]["altitude"], 35200)  # a small overshoot

    def test_climbing_above_the_assigned_altitude_continues_for_a_few_minutes(self):
        steps = fly(24300, 2000, 23000)
        self.assertEqual({step["why"] for step in steps}, {"ABOVE_ASSIGNED"})
        self.assertGreater(steps[20]["altitude"], 29000)
        self.assertEqual(steps[-1]["altitude"] % 1000, 0)
        self.assertLess(steps[-1]["altitude"], 34000)

    def test_descents_level_off_at_an_assigned_altitude_below(self):
        steps = fly(38000, -1500, 33000)
        self.assertAlmostEqual(steps[5]["altitude"], 36500, delta=200)
        self.assertEqual((steps[-1]["altitude"], steps[-1]["why"]), (33000, "ASSIGNED"))
        self.assertLess(fly(34000, -1500, 35000)[50]["altitude"], 21000)  # still shows cruise

    def test_level_aircraft_stay_level(self):
        for assigned in (23000, 35000, 41000, None):
            self.assertEqual({step["altitude"] for step in fly(35040, 0, assigned)}, {35000})

    def test_types_climb_differently(self):
        def reached(aircraft_type, ground_speed=300):
            return fly(10000, 2000, 41000, aircraft_type=aircraft_type, ground_speed=ground_speed)[40]["altitude"]

        self.assertGreater(reached("CL60"), reached("A388") + 4000)
        self.assertEqual(reached("ZZZZ"), reached(None))

    def test_unknown_types_use_their_speed(self):
        self.assertEqual(get_performance("ZZZZ", True, 15000, 380)[0], "JET")
        self.assertEqual(get_performance("ZZZZ", True, 15000, 210)[0], "PROPELLER")
        self.assertEqual(get_performance("b738", True, 15000, 380)[0], "B738")

    def test_speeds_up_above_10000_feet(self):
        steps = fly(8000, 2500, 35000, aircraft_type="B738", ground_speed=275)
        self.assertGreater(max(step["ground_speed"] for step in steps), 400)
        self.assertEqual(steps[0]["ground_speed"], 275)

    def test_an_unusual_rate_changes_to_the_usual_one(self):
        _, curves = get_performance("B738", True, 12000, 350)
        steps = fly(12000, 5000, 41000, aircraft_type="B738", ground_speed=350)
        self.assertAlmostEqual(steps[0]["vertical_speed"], 5000, delta=5)
        self.assertLess(steps[40]["vertical_speed"], 1.3 * interpolate(curves["rate"], steps[40]["altitude"]))

    def test_altitude_guess(self):
        for alt, vs, assigned, other, expected in (
                (35000, 0, 23000, 35000, None),
                (38000, -1000, 33000, 35000, None),
                (34000, -1000, 35000, 30000, "UNKNOWN_DESCENT"),
                (34000, -1000, None, 30000, "UNKNOWN_DESCENT"),
                (24300, 2000, 23000, 27000, "ABOVE_ASSIGNED_ALTITUDE"),
                (20000, 2000, 35000, 29000, "CLIMBING_THROUGH"),
                (20000, 2000, 35000, 34000, "CLIMBING_THROUGH"),
                (20000, 2000, None, 29000, "CLIMBING_THROUGH"),
                (20000, 2000, 35000, 35000, None)):
            self.assertEqual(altitude_guess(alt, vs, assigned, other), expected, (alt, vs, assigned, other))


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
            return [pilot["callsign"] for pilot in vatsim_data_fetch.fetch_vatsim_data() if pilot["is_inside"]], get

    def test_request_has_a_timeout(self):
        callsigns, get = self.fetch()
        self.assertEqual(callsigns, [])
        self.assertGreater(get.call_args.kwargs["timeout"], 0)

    @staticmethod
    def pilot(callsign, latitude, altitude, longitude=-77, **overrides):
        return {"callsign": callsign, "latitude": latitude, "longitude": longitude, "altitude": altitude,
                "groundspeed": 450, "heading": 90, "flight_plan": {"flight_rules": "I"}} | overrides

    def test_aircraft_with_missing_data_are_skipped(self):
        callsigns, _ = self.fetch(self.pilot("OK", 41.5, 30000), self.pilot("A", 41.5, 30000, groundspeed=None),
                                  self.pilot("B", 41.5, 30000, heading=None), self.pilot("C", 41.5, None))
        self.assertEqual(callsigns, ["OK"])

    def test_aircraft_below_fl180_are_not_inside(self):
        callsigns, _ = self.fetch(self.pilot("LOW", 37.5, 17999), self.pilot("BELOW_HIGH", 41.5, 17999),
                                  self.pilot("HIGH", 41.5, 18000))
        self.assertEqual(callsigns, ["HIGH"])

    @patch.object(vatsim_data_fetch, "batch_compute_vertical_speed", side_effect=lambda pilots: pilots)
    def test_aircraft_that_could_get_inside_are_kept(self, _):
        # the bounding box ends at 42N and 76W
        pilots = [self.pilot("NEAR", 45.2, 35000), self.pilot("FAR", 45.5, 35000), self.pilot("EAST", 41, 35000, -72),
                  self.pilot("FAR_EAST", 41, 35000, -71), self.pilot("CLIMBING", 41, 8000), self.pilot("LOW", 41, 7999)]
        with patch.object(vatsim_data_fetch.requests, "get", return_value=Mock(json=Mock(return_value={"pilots": pilots}))), \
                patch.object(vatsim_data_fetch, "get_artcc_boundary", side_effect=lambda _, name: self.BOUNDARIES[name]):
            found = {pilot["callsign"]: pilot["is_inside"] for pilot in vatsim_data_fetch.fetch_vatsim_data()}
        self.assertEqual(found, {"NEAR": False, "EAST": False, "CLIMBING": False})

    @patch.object(boundary, "ALTITUDE_FLOOR_FT", 10000)  # the LOW boundary only matters with a lower floor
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
