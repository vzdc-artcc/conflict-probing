import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from core.boundary import get_boundary_geojson
from core.flightplan_route import route_to_lat_lon
from utils import faa, navdb

NASR_CSVS = {
    "APT_BASE": 'ARPT_ID,ELEV,LAT_DECIMAL,LONG_DECIMAL\n"IAD",312.4,38.9,-77.4\n"ATL",1026,33.6,-84.4\n',
    "NAV_BASE": 'NAV_ID,LAT_DECIMAL,LONG_DECIMAL\n"AML",38.9,-77.5\n"AML",1,1\n',
    "FIX_BASE": 'FIX_ID,LAT_DECIMAL,LONG_DECIMAL\n"FIXAA",38,-77\n"FIXBB",37,-78\n"FIXCC",36,-79\n"FIXDD",35,-80\n',
    "AWY_BASE": 'AWY_ID,AIRWAY_STRING\n"Q97","FIXAA FIXBB FIXCC FIXDD"\n',
    "DP_RTE": 'ROUTE_NAME,TRANSITION_COMPUTER_CODE,POINT_SEQ,POINT\n"T","TESTT1.FIXCC",10,"FIXAA"\n'
              '"T","TESTT1.FIXCC",20,"FIXBB"\n"T","TESTT1.FIXCC",100,"FIXCC"\n',
    "STAR_RTE": 'ROUTE_NAME,TRANSITION_COMPUTER_CODE,POINT_SEQ,POINT\n"BODY","",10,"FIXDD"\n'
                '"T","FIXAA.ARRIV2",10,"FIXAA"\n"T","FIXAA.ARRIV2",20,"FIXBB"\n"T","FIXAA.ARRIV2",100,"FIXCC"\n',
    "ARB_SEG": 'LOCATION_ID,ALTITUDE,TYPE,POINT_SEQ,LAT_DECIMAL,LONG_DECIMAL\n'
               '"ZDC","HIGH","ARTCC",100,36,-75\n"ZDC","HIGH","ARTCC",20,39,-80\n"ZDC","HIGH","ARTCC",30,39,-75\n'
               '"ZDC","LOW","ARTCC",10,1,1\n"ZDC","HIGH","FIR",10,2,2\n"ZNY","HIGH","ARTCC",10,3,3\n',
    "ATC_BASE": 'SITE_NO,FACILITY_ID,ICAO_ID,TWR_HRS\n"24226.1","IAD","KIAD","24"\n"","PCT","",""\n"00103.","00R","",""\n',
}
PRD_CSV = "﻿Orig,Route String,Dest,Hours1,Hours2,Hours3,Type,Area,Altitude,Aircraft,Direction,Seq,DCNTR,ACNTR\n" \
          "IAD,IAD FIXAA ATL,ATL,,,,H,,5000,,,2,ZDC,ZTL\nIAD,IAD FIXBB ACY,ACY,,,,TEC,,,,,1,ZDC,ZDC\n"


def nasr_zip(csvs):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in csvs.items():
            archive.writestr(f"{name}.csv", text.encode("latin-1"))
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, content, status_code=200):
        self.content = content
        self.status_code = status_code
        self.headers = {"Content-Type": "application/zip"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        for start in range(0, len(self.content), size):
            yield self.content[start:start + size]


class NavdataTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        for patcher in (patch.object(navdb, "NAVDATA_DB_FILE", str(Path(temp_dir.name) / "navdata.db")),
                        patch.object(faa, "DATA_DIR", temp_dir.name)):
            patcher.start()
            self.addCleanup(patcher.stop)
        navdb.close_reader()
        self.addCleanup(navdb.close_reader)
        self.addCleanup(faa.clear_navdata_cache)
        self.refresh_nasr(NASR_CSVS)
        with patch.object(faa.requests, "get", return_value=FakeResponse(PRD_CSV.encode())):
            faa.refresh_prd()

    def refresh_nasr(self, csvs):
        with patch.object(faa.requests, "get", return_value=FakeResponse(nasr_zip(csvs))):
            faa.refresh_nasr()

    def names(self, route):
        return [point["name"] for point in route_to_lat_lon(route)]

    def test_atc_data_keeps_every_column_and_type(self):
        expected = {"SITE_NO": 24226.1, "FACILITY_ID": "IAD", "ICAO_ID": "KIAD", "TWR_HRS": "24"}
        self.assertEqual(faa.get_atc_data("iad"), expected)
        self.assertEqual(faa.get_atc_data("KIAD"), expected)
        self.assertEqual(faa.get_atc_data("00R")["SITE_NO"], 103.0)
        self.assertIsNone(faa.get_atc_data("ZZZ"))
        self.assertIsNone(faa.get_atc_data(""))

    def test_atc_data_without_site_number_is_valid_json(self):
        data = faa.get_atc_data("PCT")
        self.assertIsNone(data["SITE_NO"])
        json.dumps(data, allow_nan=False)

    def test_artcc_boundary(self):
        self.assertEqual(faa.get_artcc_boundary("ZDC", "HIGH"), [(39.0, -80.0), (39.0, -75.0), (36.0, -75.0)])
        with self.assertRaises(RuntimeError):
            faa.get_artcc_boundary("ZZZ", "HIGH")

    def test_boundary_geojson(self):
        low = '"ZDC","LOW","ARTCC",20,1,2\n"ZDC","LOW","ARTCC",30,2,2\n'
        self.refresh_nasr({**NASR_CSVS, "ARB_SEG": NASR_CSVS["ARB_SEG"] + low})
        features = get_boundary_geojson()["features"]
        self.assertEqual([feature["properties"] for feature in features], [
            {"artcc": "ZDC", "structure": "LOW", "floor_ft": 10000, "ceiling_ft": 18000},
            {"artcc": "ZDC", "structure": "HIGH", "floor_ft": 18000, "ceiling_ft": None},
        ])
        self.assertEqual([feature["geometry"]["coordinates"] for feature in features], [
            [[[1, 1], [2, 1], [2, 2], [1, 1]]],
            [[[-80, 39], [-75, 39], [-75, 36], [-80, 39]]],
        ])

    def test_prd_routes(self):
        self.assertEqual([r["destination"] for r in faa.get_prd_routes(departure="iad")], ["ATL", "ACY"])
        self.assertEqual(faa.get_prd_routes(departure="IAD", arrival="ATL"), [{
            "origin": "IAD", "route": "IAD FIXAA ATL", "destination": "ATL", "hours1": None, "hours2": None,
            "hours3": None, "type": "H", "area": None, "altitude": "5000", "aircraft": None, "flow": None,
            "seq": 2, "d_artcc": "ZDC", "a_artcc": "ZTL",
        }])

    def test_route_decoding(self):
        self.assertEqual(self.names("KIAD FIXAA Q97 FIXDD KATL"), ["KIAD", "FIXAA", "FIXBB", "FIXCC", "FIXDD", "KATL"])
        self.assertEqual(self.names("KIAD TESTT1 FIXCC KATL"), ["KIAD", "FIXAA", "FIXBB", "FIXCC", "KATL"])
        self.assertEqual(self.names("KATL FIXAA ARRIV2 KIAD"), ["KATL", "FIXAA", "FIXBB", "FIXCC", "KIAD"])
        self.assertEqual(faa.get_lat_lon("AML"), (38.9, -77.5))
        self.assertIsNone(faa.get_lat_lon("IAD"))

    def test_procedures_follow_flight_order_when_nasr_reverses_them(self):
        def reverse(text):
            header, *rows = text.splitlines()
            sequence = {"10": "100", "20": "20", "100": "10"}
            fields = [row.split(",") for row in rows]
            return "\n".join([header] + [",".join([r[0], r[1], sequence[r[2]], r[3]]) for r in fields]) + "\n"

        self.refresh_nasr(NASR_CSVS | {name: reverse(NASR_CSVS[name]) for name in ("DP_RTE", "STAR_RTE")})
        self.assertEqual(self.names("KIAD TESTT1 FIXCC KATL"), ["KIAD", "FIXAA", "FIXBB", "FIXCC", "KATL"])
        self.assertEqual(self.names("KATL FIXAA ARRIV2 KIAD"), ["KATL", "FIXAA", "FIXBB", "FIXCC", "KIAD"])

    def test_routes_sharing_a_transition_code_are_not_mixed(self):
        self.refresh_nasr(NASR_CSVS | {"STAR_RTE": NASR_CSVS["STAR_RTE"].replace(
            '"T","FIXAA.ARRIV2",10,', '"OTHER","FIXAA.ARRIV2",10,"FIXDD"\n"OTHER","FIXAA.ARRIV2",20,"FIXCC"\n'
                                      '"T","FIXAA.ARRIV2",10,')})
        self.assertEqual(self.names("KATL FIXAA ARRIV2 KIAD"), ["KATL", "FIXAA", "FIXBB", "FIXCC", "KIAD"])

    def test_airways_expand_in_both_directions(self):
        self.assertEqual(self.names("FIXAA Q97 FIXDD"), ["FIXAA", "FIXBB", "FIXCC", "FIXDD"])
        self.assertEqual(self.names("FIXDD Q97 FIXAA"), ["FIXDD", "FIXCC", "FIXBB", "FIXAA"])
        self.assertEqual(self.names("FIXDD Q97 KATL"), ["FIXDD", "KATL"])

    def test_consecutive_repeated_points_are_merged(self):
        self.assertEqual(self.names("KIAD FIXAA FIXAA/N0450F350 KATL"), ["KIAD", "FIXAA", "KATL"])

    def test_refresh_replaces_data_and_cached_lookups(self):
        self.assertEqual(faa.get_lat_lon("FIXAA"), (38.0, -77.0))
        self.refresh_nasr(NASR_CSVS | {"FIX_BASE": 'FIX_ID,LAT_DECIMAL,LONG_DECIMAL\n"FIXAA",40,-70\n'})
        self.assertEqual(faa.get_lat_lon("FIXAA"), (40.0, -70.0))
        self.assertIsNone(faa.get_lat_lon("FIXBB"))

    def test_failed_refresh_keeps_old_data(self):
        for broken in ({k: v for k, v in NASR_CSVS.items() if k != "ATC_BASE"}, NASR_CSVS | {"ATC_BASE": ""}):
            with self.assertRaises(RuntimeError):
                self.refresh_nasr(broken)
            faa.clear_navdata_cache()
            self.assertEqual(faa.get_lat_lon("FIXAA"), (38.0, -77.0))
            self.assertEqual(faa.get_atc_data("IAD")["TWR_HRS"], "24")

    def test_non_utf8_csv_is_read_as_latin_1(self):
        self.refresh_nasr(NASR_CSVS | {"ATC_BASE": 'FACILITY_ID,ICAO_ID,CITY\n"SJU","TJSJ","BAYAM\xd3N"\n'})
        self.assertEqual(faa.get_atc_data("SJU")["CITY"], "BAYAM\xd3N")


if __name__ == "__main__":
    unittest.main()
