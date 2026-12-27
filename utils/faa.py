import csv
import io
import re
import sqlite3
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import requests

from config import (CIFP_CYCLE_START, CIFP_DOWNLOAD_URL, DATA_DIR, NASR_DOWNLOAD_URL, NASR_REQUIRED_FILES,
                    PRD_DOWNLOAD_URL)
from utils.great_circle import great_circle_destination
from utils.navdb import query, replace_tables

DOWNLOAD_CHUNK_BYTES = 64 * 1024


def get_nasr_zip_name(date):
    return date.strftime("%d_%b_%Y_CSV.zip")


def _save_response(response, file):
    for chunk in response.iter_content(DOWNLOAD_CHUNK_BYTES):
        file.write(chunk)


def save_current_nasr_zip(file):
    """Stream the newest NASR zip from the last 28 days into an open binary file."""
    for days_back in range(0, 28):
        date = datetime.now(timezone.utc) - timedelta(days=days_back)
        zip_name = get_nasr_zip_name(date)
        test_url = NASR_DOWNLOAD_URL + zip_name
        with requests.get(test_url, timeout=10, stream=True) as response:
            print(f"Testing NASR URL: {test_url} - Status Code: {response.status_code}")
            if response.status_code == 200 and response.headers.get('Content-Type') == 'application/zip':
                _save_response(response, file)
                print(f"Downloaded NASR zip file: {zip_name}")
                return

    raise RuntimeError("Could not find a valid NASR zip file in the last 28 days.")


def _temporary_file():
    Path(DATA_DIR).mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryFile(dir=DATA_DIR)


def refresh_nasr():
    """Download the current NASR CSVs and load the required ones into the navdata database."""
    with _temporary_file() as file:
        save_current_nasr_zip(file)

        with zipfile.ZipFile(file) as archive:
            members = {Path(m).name.upper(): m for m in archive.namelist()}
            missing = [name for name in NASR_REQUIRED_FILES if name.upper() not in members]
            if missing:
                raise RuntimeError("NASR archive is missing: " + ", ".join(missing))

            replace_tables({
                Path(name).stem: lambda member=members[name.upper()]: archive.open(member)
                for name in NASR_REQUIRED_FILES
            })
    clear_navdata_cache()


def refresh_prd():
    """Download the FAA preferred routes and load them into the navdata database."""
    with _temporary_file() as file:
        with requests.get(PRD_DOWNLOAD_URL, timeout=30, stream=True) as response:
            if response.status_code != 200:
                raise RuntimeError(f"Failed to download PRD data: HTTP {response.status_code}")
            _save_response(response, file)
        file.flush()

        def open_csv():
            file.seek(0)
            # closefd=False: a retry with another encoding must be able to reopen the file
            return open(file.fileno(), "rb", closefd=False)

        replace_tables({"PRD": open_csv})


def get_cifp_url(today):
    start = date.fromisoformat(CIFP_CYCLE_START)
    return (start + timedelta(days=(today - start).days // 28 * 28)).strftime(CIFP_DOWNLOAD_URL)


def refresh_cifp():
    """Download the FAA's coded procedures and load the STARs into the navdata database."""
    with _temporary_file() as file, _temporary_file() as rows:
        with requests.get(get_cifp_url(datetime.now(timezone.utc).date()), timeout=30, stream=True) as response:
            if response.status_code != 200:
                raise RuntimeError(f"Failed to download CIFP data: HTTP {response.status_code}")
            _save_response(response, file)

        with zipfile.ZipFile(file) as archive:
            member = next((name for name in archive.namelist() if Path(name).name.startswith("FAACIFP")), None)
            if member is None:
                raise RuntimeError("CIFP archive has no FAACIFP file")
            with archive.open(member) as raw, io.TextIOWrapper(rows, "utf-8", newline="", write_through=True) as text:
                writer = csv.writer(text)
                writer.writerow(["AIRPORT", "STAR", "ROUTE_TYPE", "TRANSITION", "POINT_SEQ", "POINT", "MIN_ALT",
                                 "MAX_ALT", "SPEED"])
                writer.writerows(_star_rows(io.TextIOWrapper(raw, "latin-1")))

                def open_csv():
                    rows.seek(0)
                    return open(rows.fileno(), "rb", closefd=False)

                replace_tables({"STAR_CROSSING": open_csv})


def _star_rows(lines):
    """The fixes of every US STAR, from the fixed-width ARINC 424 records of the CIFP file."""
    for line in lines:
        # P/E is a STAR, and continuation records have no fix
        if not line.startswith("SUSAP") or line[12] != "E" or line[38] not in "01":
            continue
        fix = line[29:34].strip()
        if not fix:
            continue
        first, second = _cifp_altitude(line[84:89]), _cifp_altitude(line[89:94])
        # +: at or above, -: at or below, B: between, blank: at
        low = {"-": None, "B": second}.get(line[82], first)
        high = None if line[82] == "+" else first
        yield [line[6:10].strip(), line[13:19].strip(), line[19], line[20:25].strip(), line[26:29], fix, low, high,
               line[99:102].strip()]


def _cifp_altitude(text):
    text = text.strip()
    if text.startswith("FL") and text[2:].isdigit():
        return int(text[2:]) * 100
    return int(text) if text.isdigit() else None


def refresh_navdata():
    refresh_nasr()
    refresh_prd()
    try:
        refresh_cifp()
    except Exception as exc:
        print(f"CIFP refresh failed, so the last STAR altitudes are kept: {exc}")


STAR_TRANSITION_TYPES = ("1", "4")
STAR_COMMON_TYPES = ("2", "5")


def get_star_points(airport, star):
    """The enroute transitions of a STAR by name, and its common part. Runway transitions are left out."""
    try:
        rows = query("SELECT ROUTE_TYPE, TRANSITION, POINT, MIN_ALT, MAX_ALT FROM STAR_CROSSING "
                     "WHERE STAR = ? AND AIRPORT = ? ORDER BY POINT_SEQ, rowid", (star, airport))
    except sqlite3.OperationalError:
        return {}, []  # it was never loaded

    transitions, common = {}, []
    for row in rows:
        point = {"name": row["POINT"], "min_altitude": row["MIN_ALT"], "max_altitude": row["MAX_ALT"]}
        if row["ROUTE_TYPE"] in STAR_TRANSITION_TYPES:
            transitions.setdefault(row["TRANSITION"], []).append(point)
        elif row["ROUTE_TYPE"] in STAR_COMMON_TYPES:
            common.append(point)
    return transitions, common


def clear_navdata_cache():
    """Drop cached lookups so refreshed data is used."""
    get_lat_lon.cache_clear()
    _get_procedures.cache_clear()


@lru_cache(maxsize=1)
def _get_procedures():
    """The numbers of every SID and STAR by name, like {"CAPSS": ["4"]}."""
    codes = [row[0].split(".")[1] for row in query("SELECT DISTINCT TRANSITION_COMPUTER_CODE FROM STAR_RTE "
                                                   "WHERE TRANSITION_COMPUTER_CODE LIKE '%.%'")]
    codes += [row[0].split(".")[0] for row in query("SELECT DISTINCT TRANSITION_COMPUTER_CODE FROM DP_RTE "
                                                    "WHERE TRANSITION_COMPUTER_CODE LIKE '%.%'")]
    procedures = {}
    for code in codes:
        procedures.setdefault(code[:-1], []).append(code[-1])
    return procedures


def get_current_procedure(procedure):
    """The current revision of a SID or STAR, as many pilots file an old one."""
    procedure = procedure.upper()
    numbers = _get_procedures().get(procedure[:-1])
    return procedure if not numbers or procedure[-1] in numbers else procedure[:-1] + numbers[-1]


def deconstruct_procedure(procedure, transition):

    if (not procedure) or (not transition):
        return []

    procedure = get_current_procedure(procedure)
    transition = transition.upper()

    star_p = _star_transition_points(f"{transition}.{procedure}", transition)
    sid_p = _sid_transition_points(f"{procedure}.{transition}", transition)

    if not sid_p and not star_p:
        if procedure.startswith(transition):
            return [transition]
        return []

    if len(sid_p) > 0 and sid_p[len(sid_p) - 1] == transition:
        sid_p = sid_p[:-1]
    elif len(star_p) > 0 and star_p[0] == transition:
        star_p = star_p[1:]

    return sid_p + star_p


def _star_transition_points(transition_code, transition):
    """Points in flight order: a STAR transition starts at its transition fix."""
    points = _transition_points("STAR_RTE", transition_code, transition)
    return points[::-1] if points and points[-1] == transition else points


def _sid_transition_points(transition_code, transition):
    """Points in flight order: a SID transition ends at its transition fix."""
    points = _transition_points("DP_RTE", transition_code, transition)
    return points[::-1] if points and points[0] == transition else points


def _transition_points(table, transition_code, transition):
    """Points of one transition in POINT_SEQ order.

    That order is not the flight order in every NASR cycle (the FAA reversed it during 2026), so
    callers must work out the direction from the transition fix.
    """
    rows = query(f"SELECT ROUTE_NAME, POINT FROM {table} WHERE TRANSITION_COMPUTER_CODE = ? "
                 "ORDER BY POINT_SEQ, rowid", (transition_code,))
    # NASR files a few transitions with another route under the same code, so keep them apart
    routes = {}
    for row in rows:
        routes.setdefault(row["ROUTE_NAME"], []).append(row["POINT"])
    for points in routes.values():
        if transition in (points[0], points[-1]):
            return points
    return next(iter(routes.values()), [])


def deconstruct_awy(awy_id, from_fix, to_fix):
    rows = query("SELECT AIRWAY_STRING FROM AWY_BASE WHERE AWY_ID = ? ORDER BY rowid", (awy_id.upper(),))

    from_fix = from_fix.upper() if from_fix else None
    to_fix = to_fix.upper() if to_fix else None

    # IDs aren't unique: V1 is on the east coast and in Hawaii
    airways = [(row["AIRWAY_STRING"] or "").split(' ') for row in rows]
    waypoints = next((airway for airway in airways if all(fix in airway for fix in (from_fix, to_fix) if fix)), None)
    if waypoints is None:
        return []

    # AIRWAY_STRING lists fixes in one direction, but airways are flown both ways
    if from_fix and to_fix and waypoints.index(from_fix) > waypoints.index(to_fix):
        waypoints.reverse()

    start_index = waypoints.index(from_fix) + 1 if from_fix else 0
    end_index = waypoints.index(to_fix) if to_fix else len(waypoints)
    return waypoints[start_index:end_index]


def _find_lat_lon(table, id_column, point):
    rows = query(f"SELECT LAT_DECIMAL, LONG_DECIMAL FROM {table} WHERE {id_column} = ? ORDER BY rowid LIMIT 1",
                 (point,))
    return tuple(rows[0]) if rows else None


def _get_magnetic_variation(navaid, lat, lon):
    """Degrees to add to a magnetic radial to get the true one."""
    # DMEs have none, so use the nearest navaid that does
    rows = query("SELECT MAG_VARN, MAG_VARN_HEMIS FROM NAV_BASE WHERE MAG_VARN IS NOT NULL ORDER BY NAV_ID <> ?, "
                 "abs(LAT_DECIMAL - ?) + abs(LONG_DECIMAL - ?) LIMIT 1", (navaid, lat, lon))
    if not rows:
        return 0
    return float(rows[0]["MAG_VARN"]) * (-1 if rows[0]["MAG_VARN_HEMIS"] == "W" else 1)


@lru_cache(maxsize=10000)
def get_lat_lon(point):
    if re.match(r"^[A-Z]{3}\d{3}\d{3}$", point):
        navaid = point[:3].upper()

        lat_lon = get_lat_lon(navaid)
        if lat_lon is None:
            return None
        lat, lon = lat_lon

        # radials are magnetic
        radial_deg = int(point[3:6]) + _get_magnetic_variation(navaid, lat, lon)
        distance_nm = int(point[6:])

        return great_circle_destination(lat, lon, radial_deg, distance_nm)

    lat_lon = _find_lat_lon("FIX_BASE", "FIX_ID", point) or _find_lat_lon("NAV_BASE", "NAV_ID", point)
    if lat_lon is None and len(point) == 4 and point[0] == 'K':
        lat_lon = _find_lat_lon("APT_BASE", "ARPT_ID", point[1:])
    return lat_lon


def get_artcc_boundary(artcc_id, altitude_structure):
    """Points of an ARTCC's HIGH or LOW boundary as (lat, lon), in order around the polygon."""
    rows = query("SELECT LAT_DECIMAL, LONG_DECIMAL FROM ARB_SEG "
                 "WHERE LOCATION_ID = ? AND ALTITUDE = ? AND TYPE = 'ARTCC' ORDER BY POINT_SEQ",
                 (artcc_id, altitude_structure))
    if len(rows) < 3:
        # without this, a missing boundary would look like an empty sky
        raise RuntimeError(f"NASR has no {altitude_structure} boundary for {artcc_id}")
    return [tuple(row) for row in rows]


def get_prd_routes(departure=None, arrival=None):
    conditions = []
    params = []
    if departure:
        conditions.append("Orig = ? COLLATE NOCASE")
        params.append(departure)
    if arrival:
        conditions.append("Dest = ? COLLATE NOCASE")
        params.append(arrival)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    return [
        {
            "origin": row["Orig"],
            "route": row["Route String"],
            "destination": row["Dest"],
            "hours1": row["Hours1"],
            "hours2": row["Hours2"],
            "hours3": row["Hours3"],
            "type": row["Type"],
            "area": row["Area"],
            "altitude": row["Altitude"],
            "aircraft": row["Aircraft"],
            "flow": row["Direction"],
            "seq": row["Seq"],
            "d_artcc": row["DCNTR"],
            "a_artcc": row["ACNTR"],
        }
        for row in query(f"SELECT * FROM PRD {where} ORDER BY rowid", params)
    ]


def get_atc_data(airport_id):
    airport_id = airport_id.upper()
    rows = query("SELECT * FROM ATC_BASE WHERE FACILITY_ID = ? OR ICAO_ID = ? ORDER BY rowid LIMIT 1",
                 (airport_id, airport_id))
    return dict(rows[0]) if rows else None
