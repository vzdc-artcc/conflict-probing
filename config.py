import inspect

REPEAT_TIME=15

VATSIM_DATA_URL = "https://data.vatsim.net/v3/vatsim-data.json"

# only aircraft inside this ARTCC's FAA boundary are probed
PROBE_ARTCC = "ZDC"
# the FAA publishes a LOW and a HIGH boundary for each ARTCC; HIGH is used at and above this altitude
HIGH_BOUNDARY_FLOOR_FT = 18000

ALTITUDE_FLOOR_FT = 10000
VS_ZERO_RANGE = (-150, 150)
# at and above this altitude aircraft fly flight levels (standard pressure) instead of true altitude
PRESSURE_ALTITUDE_FLOOR_FT = 18000

WAYPOINT_TOLERANCE_NM = 10

PREDICTION_MINUTES_AHEAD = 20
PREDICTION_PRECISION_MINUTES = 0.8
# conflicts are checked this many times per prediction step, so fast head-on traffic isn't missed between steps
CONFLICT_CHECKS_PER_STEP = 4

LATERAL_SEPARATION_RED_NM = 5.0
# account for pressure differences
VERTICAL_SEPARATION_RED_FT = 750.0
LATERAL_SEPARATION_YELLOW_NM = 12.0
VERTICAL_SEPARATION_YELLOW_FT = 1000.0
VERTICAL_TOLERANCE_FT = 300

DATA_DIR = "data"
NAVDATA_DB_FILE = DATA_DIR + "/navdata.db"

NASR_DOWNLOAD_URL = "https://nfdc.faa.gov/webContent/28DaySub/extra/"
NASR_REQUIRED_FILES = [
    "APT_BASE.csv",
    "ARB_SEG.csv",
    "AWY_BASE.csv",
    "DP_RTE.csv",
    "FIX_BASE.csv",
    "NAV_BASE.csv",
    "STAR_RTE.csv",
    "ATC_BASE.csv",
]

PRD_DOWNLOAD_URL = "https://www.fly.faa.gov/rmt/data_file/prefroutes_db.csv"

VERTICAL_SPEED_CACHE_FILE = "data/vertical_speed_data.json"
DATA_CACHE_FILE = "data/cache.json"

def print_config_vars():
    for name, val in globals().items():
        if name.startswith('__'):
            continue
        if inspect.isroutine(val) or inspect.isclass(val) or inspect.ismodule(val):
            continue
        print(f"\t{name} = {repr(val)} ")

def config_vars():
    cfg = {}
    for name, val in globals().items():
        if name.startswith('__'):
            continue
        if inspect.isroutine(val) or inspect.isclass(val) or inspect.ismodule(val):
            continue
        cfg[name] = val
    return cfg