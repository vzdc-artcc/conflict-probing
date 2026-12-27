import inspect

REPEAT_TIME=15

VATSIM_DATA_URL = "https://data.vatsim.net/v3/vatsim-data.json"

# only aircraft inside this ARTCC's FAA boundary are probed
PROBE_ARTCC = "ZDC"
# the FAA publishes a LOW and a HIGH boundary for each ARTCC; HIGH is used at and above this altitude
HIGH_BOUNDARY_FLOOR_FT = 18000

ALTITUDE_FLOOR_FT = 18000
VS_ZERO_RANGE = (-150, 150)
# the rate of an aircraft becomes the usual one of its type: the difference shrinks to a third in this time
RATE_MEMORY_MINUTES = 4
# for climbs without a known altitude to stop at
MAX_ALTITUDE_FT = 45000
# to tell when a level aircraft must start down for its STAR
STAR_DESCENT_RATE_FPM = 2300
# the most to meet a STAR restriction. If this isn't enough, it crosses too high
MAX_STAR_DESCENT_RATE_FPM = 6000
# at and above this altitude aircraft fly flight levels (standard pressure) instead of true altitude
PRESSURE_ALTITUDE_FLOOR_FT = 18000

# aircraft outside the boundary are also predicted if they are this near and at least this high
TRACK_MARGIN_NM = 200
TRACK_FLOOR_FT = 8000

WAYPOINT_TOLERANCE_NM = 10

PREDICTION_MINUTES_AHEAD = 20
PREDICTION_PRECISION_MINUTES = 0.8
# conflicts are checked this many times per prediction step, so fast head-on traffic isn't missed between steps
CONFLICT_CHECKS_PER_STEP = 4
# a conflict is shown once it is in this many of the last updates, or at once if RED in less than FIRM_CONFLICT_MINUTES, ...
CONFIRM_UPDATES = 2
CONFIRM_WINDOW_UPDATES = 3
# ... and kept while it is missing from this many
HOLD_UPDATES = 3
# conflicts are ignored if both aircraft are outside (or below ALTITUDE_FLOOR_FT) for longer than this before and after
MAX_MINUTES_OUTSIDE = 1
# an aircraft level at the floor can be reported slightly below it
FLOOR_TOLERANCE_FT = 100

LATERAL_SEPARATION_RED_NM = 5.0
# account for pressure differences
VERTICAL_SEPARATION_RED_FT = 750.0
LATERAL_SEPARATION_YELLOW_NM = 12.0
VERTICAL_SEPARATION_YELLOW_FT = 1000.0
VERTICAL_TOLERANCE_FT = 300

# an aircraft climbing past its assigned altitude is only predicted to climb this long
CLIMB_ABOVE_ASSIGNED_MINUTES = 4
# conflicts that start sooner than this are FIRM, unless they are a what-if
FIRM_CONFLICT_MINUTES = 3
# level aircraft are also checked as if they climbed or descended, this far ahead
WHAT_IF_MINUTES = 10
# descents usually start this far out for each 1,000 ft, ...
DESCENT_NM_PER_1000_FT = 3
# ... plus this
DESCENT_END_NM = 10
# level this far below the assigned altitude is probably a temporary altitude
CLIMB_AGAIN_MIN_FT = 1000
# consecutive VATSIM updates above the assigned altitude before an aircraft is flagged
ABOVE_ASSIGNED_UPDATES = 2

# an aircraft is on a heading if its track is further than this from its next waypoint, ...
HEADING_DEGREES = 20
# ... isn't within this of a later one, which would be a direct to, ...
DIRECT_TO_DEGREES = 5
# ... and it isn't turning: its last two tracks agree within this
STEADY_TRACK_DEGREES = 10
# headings are only predicted this far, ...
HEADING_PREDICTION_MINUTES = 4
# ... and turns off the route this far
TURNING_PREDICTION_MINUTES = 1
# further off, we probably couldn't decode the part of the route that it flies
MAX_ROUTE_DEVIATION_NM = 60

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

# altitude restrictions of STARs. The file name has the start of the 28-day cycle
CIFP_DOWNLOAD_URL = "https://aeronav.faa.gov/Upload_313-d/cifp/CIFP_%y%m%d.zip"
CIFP_CYCLE_START = "2026-12-24"

PRD_DOWNLOAD_URL = "https://www.fly.faa.gov/rmt/data_file/prefroutes_db.csv"

VERTICAL_SPEED_CACHE_FILE = "data/vertical_speed_data.json"
DATA_CACHE_FILE = "data/cache.json"
DEBUG_FILE = "data/debug.json"


def config_vars():
    cfg = {}
    for name, val in globals().items():
        if name.startswith('__'):
            continue
        if inspect.isroutine(val) or inspect.isclass(val) or inspect.ismodule(val):
            continue
        cfg[name] = val
    return cfg
