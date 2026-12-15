import re
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import requests

from config import DATA_DIR, NASR_DOWNLOAD_URL, NASR_REQUIRED_FILES, PRD_DOWNLOAD_URL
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


def refresh_navdata():
    refresh_nasr()
    refresh_prd()


def clear_navdata_cache():
    """Drop cached lookups so refreshed data is used."""
    get_lat_lon.cache_clear()


def deconstruct_procedure(procedure, transition):

    if (not procedure) or (not transition):
        return []

    procedure = procedure.upper()
    transition = transition.upper()

    star_p = _procedure_points("STAR_RTE", f"{transition}.{procedure}")
    sid_p = _procedure_points("DP_RTE", f"{procedure}.{transition}")

    if not sid_p and not star_p:
        if procedure.startswith(transition):
            return [transition]
        return []

    if len(sid_p) > 0 and sid_p[len(sid_p) - 1] == transition:
        sid_p = sid_p[:-1]
    elif len(star_p) > 0 and star_p[0] == transition:
        star_p = star_p[1:]

    return sid_p + star_p


def _procedure_points(table, transition_code):
    # NASR numbers points in reverse flight order
    rows = query(f"SELECT POINT FROM {table} WHERE TRANSITION_COMPUTER_CODE = ? ORDER BY POINT_SEQ DESC, rowid",
                 (transition_code,))
    return [row["POINT"] for row in rows]


def deconstruct_awy(awy_id, from_fix, to_fix):
    rows = query("SELECT AIRWAY_STRING FROM AWY_BASE WHERE AWY_ID = ? ORDER BY rowid LIMIT 1", (awy_id.upper(),))

    if not rows or not rows[0]["AIRWAY_STRING"]:
        return []

    waypoints = rows[0]["AIRWAY_STRING"].split(' ')

    if from_fix:
        from_fix = from_fix.upper()
        if from_fix in waypoints:
            start_index = waypoints.index(from_fix) + 1
            waypoints = waypoints[start_index:]
        else:
            return []

    if to_fix:
        to_fix = to_fix.upper()
        if to_fix in waypoints:
            end_index = waypoints.index(to_fix)
            waypoints = waypoints[:end_index]
        else:
            return []

    return waypoints


def _find_lat_lon(table, id_column, point):
    rows = query(f"SELECT LAT_DECIMAL, LONG_DECIMAL FROM {table} WHERE {id_column} = ? ORDER BY rowid LIMIT 1",
                 (point,))
    return tuple(rows[0]) if rows else None


@lru_cache(maxsize=10000)
def get_lat_lon(point):
    if re.match(r"^[A-Z]{3}\d{3}\d{3}$", point):
        navaid = point[:3].upper()

        lat_lon = get_lat_lon(navaid)
        if lat_lon is None:
            return None
        lat, lon = lat_lon

        radial_deg = int(point[3:6])
        distance_nm = int(point[6:])

        return great_circle_destination(lat, lon, radial_deg, distance_nm)

    lat_lon = _find_lat_lon("FIX_BASE", "FIX_ID", point) or _find_lat_lon("NAV_BASE", "NAV_ID", point)
    if lat_lon is None and len(point) == 4 and point[0] == 'K':
        lat_lon = _find_lat_lon("APT_BASE", "ARPT_ID", point[1:])
    return lat_lon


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
