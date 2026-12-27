# vZDC conflict-probing

FastAPI service for the virtual Washington ARTCC (vZDC) on VATSIM. The name undersells it: conflict
probing was the original feature, but the service is now the **internal hub for aeronautical/navigational
data** that other vZDC applications call. New nav-data needs generally belong here as another endpoint.

**Exposure:** it runs in Kubernetes behind a ClusterIP only and is never reachable from outside the cluster.
That is why there is no auth, CORS or rate limiting. Callers are other in-cluster apps, so response JSON keys
are a contract with code outside this repo: don't rename them casually.

## Endpoints (`api.py`)

| Endpoint | Params | Returns |
|---|---|---|
| `GET /data` | none | `{alerts, non_alerts, timestamp}` from the conflict probe (cached), or `{"status": "initializing, please wait"}` if there is no cache file |
| `GET /decode` | `route` | `[{name, latitude, longitude}]`, the route string expanded to coordinates. Blank route gives `[]` |
| `GET /atc_data` | `id` (FAA or ICAO, any case) | The raw NASR `ATC_BASE` row (tower hours, approach/departure provider, callsigns...), or `null` |
| `GET /prd` | `origin` and/or `dest` | FAA preferred routes. Keys are renamed in `get_prd_routes`. With neither param, a 200 with an `error` key |
| `GET /boundary` | none | GeoJSON `FeatureCollection` of the area that is probed: a `LOW` and a `HIGH` polygon, with `artcc`, `structure`, `floor_ft` and `ceiling_ft` (`null` if unlimited) as properties. The IDS map draws it |
| `GET /debug` | `callsign` | Everything the probe knows about one aircraft: its predicted path in stages and why, its conflicts, and the nearest others. `null` if it isn't predicted. A blank callsign gives the list of callsigns. For the debug page of the IDS |
| `GET /config` | none | Every constant in `config.py` |

`/prd` matches FAA 3-letter IDs (`IAD`); `KIAD` returns `[]`. `/decode` is the opposite: airports need the
`K` prefix, and input must be uppercase.

## Layout

- `api.py`: app, startup, background threads, `/data` caching
- `config.py`: all tunables, file paths and URLs. There are no env vars. Anything added here shows up in `/config`
- `conflict_probing.py`: the probe, whose steps are in `core/` (see "Conflict probe")
- `core/flightplan_route.py`: route decoding. `core/explanation.py`: what `/debug` returns
- `staging/`: traffic without live data, and what makes it
- `utils/faa.py`: NASR/PRD downloads (`refresh_navdata`) and the fix/airway/procedure/PRD/ATC lookups
- `utils/navdb.py`: the SQLite store: CSV loading, column types, indexes, the shared read connection
- `utils/great_circle.py`: spherical geometry (nautical miles, degrees)
- `utils/vertical_speed.py`: derives vertical speed from altitude history
- `data/`: generated at runtime and gitignored (`navdata.db`, `cache.json`, `debug.json`, `vertical_speed_data.json`). Paths are
  relative, so run from the repo root

## Data sources and refresh

| Source | Used for | Refresh |
|---|---|---|
| VATSIM v3 feed | live aircraft | on demand via `/data`, when older than `REPEAT_TIME` (15 s) |
| FAA NASR 28-day CSV zip | fixes, navaids, airports, airways, SIDs, STARs, ATC facilities, ARTCC boundaries | startup, and nightly at local midnight |
| FAA CIFP zip (ARINC 424, fixed width) | altitude restrictions of STARs | same as NASR. If it fails, the last ones are kept and startup continues |
| FAA PRD `prefroutes_db.csv` | preferred routes | same as NASR, plus a 7-day loop |

- NASR: tries today's date and walks back up to 28 days until a zip exists, then loads only
  `NASR_REQUIRED_FILES`. Downloads are streamed to a temporary file and into `data/navdata.db`.
- CIFP: the URL needs the exact start date of the 28-day cycle, counted from `CIFP_CYCLE_START`. Only STARs are loaded, into
  `STAR_CROSSING`, which has our column names.
- Each refresh replaces its tables in one transaction: readers see the old data until it commits, and a failure
  keeps the old data.
- **Tables keep every FAA column**, even those no endpoint returns yet, because this is a data hub.
- **Keep the data on disk.** The app uses about 65 MB; it used about 300 MB when pandas held the tables in memory.
  Query the rows you need rather than loading tables, and don't put an unbounded cache on anything keyed by live data.
- **Adding a NASR dataset:** add the CSV to `NASR_REQUIRED_FILES` and its lookup columns to `INDEXES` in
  `navdb.py`, then read it with `query()`. Columns are text unless listed in `FLOAT_COLUMNS`/`INTEGER_COLUMNS`,
  and those types are what the API returns.
- Anything caching nav data must be cleared in `clear_navdata_cache()`, as `get_lat_lon`'s `lru_cache` is.
- `/data` is stale-while-revalidate: it returns the old cache and refreshes in the background, so the first
  response after an idle period can be very old. Consumers should check `timestamp`.
- `update_lock` drops overlapping refreshes; `cache_lock` guards the cache file. Both, and `last_update`, are
  per process, so this assumes a single uvicorn worker.

## Conflict probe

`conflict_probing.py` runs the steps, and each step is in `core/`:

1. `vatsim_data_fetch.py`: IFR pilots inside the ZDC boundary at or above FL180. Those within `TRACK_MARGIN_NM` and above
   `TRACK_FLOOR_FT` are predicted too, but only count once they get inside.
2. `flight.py`: a `Flight` for each aircraft. It decodes the route, finds the first segment within 10 NM and what the aircraft
   flies to (`course.py`), and predicts 0 to 20 minutes ahead (`flight_simulation.py`), or until it lands.
   `p_steps` has one entry per 0.8 minutes, but conflicts are checked 4 times per step so fast head-on traffic isn't missed.
3. `conflicts.py`: compares all pairs. RED is < 5 NM and < 750 ft; YELLOW is < 12 NM and < 1000 ft. Ignored when both
   aircraft are outside the boundary, or below FL180, for more than `MAX_MINUTES_OUTSIDE`.
4. `conflict_history.py`: hides flicker. A conflict is in `/data` once it is in `CONFIRM_UPDATES` of the last
   `CONFIRM_WINDOW_UPDATES` updates, or at once if RED and near, and stays until it is missing for more than `HOLD_UPDATES`.
   The history is in memory.
5. Each aircraft has its most important conflict: FIRM before MAYBE, then highest severity, then earliest. All of them are in
   `conflicts`, in the same order and with the same keys, so that the IDS can hide one without hiding the others.

**Assigned altitude:** `flight_plan.altitude` is the hard altitude, not only filed cruise: controllers' ERAM `QZ` amends it, as
`QU` amends the route. Temporary altitudes (most descend vias and stops in a climb), headings and speeds are only in vNAS,
which needs a controller login. So `simulate` assumes:

- Level aircraft stay level, whatever their assigned altitude.
- Climbs level off at the assigned altitude. More than 300 ft above it, it is out of date (or the pilot climbs without a
  clearance), so the climb continues for `CLIMB_ABOVE_ASSIGNED_MINUTES`, and `above_assigned_altitude` is true after
  `ABOVE_ASSIGNED_UPDATES` updates.
- Descents level off at an assigned altitude below the aircraft. Otherwise they follow the STAR, or continue without one.
- Aircraft are often a few feet above their assigned altitude. If level there, it isn't a clearance to descend
  (`is_level_at_assigned`). Doing the same for aircraft that just started down made the predicted descents worse.

**What if** (`what_if.py`): late alerts are most often a level aircraft that started down. So a level aircraft on its route is
also checked as if it descends from the usual point (`DESCENT_NM_PER_1000_FT`) or where its STAR needs it to, or as if it climbs
now if it is `CLIMB_AGAIN_MIN_FT` below its assigned altitude. This only finds conflicts within `WHAT_IF_MINUTES`, for pairs without
another one. They are always MAYBE, with `COULD_DESCEND` or `COULD_CLIMB`. The aircraft's own `p_steps` stay level: the path of
the what-if is in `p_steps` of that entry of `conflicts`.

**Performance** (`performance.py`): `aircraft_performance.json` has the usual rate and ground speed of each type by altitude, learned
from recorded events. Unknown types use `JET` or `PROPELLER`, by their speed.

- The rate starts as the aircraft's own and becomes the usual one (`RATE_MEMORY_MINUTES`).
- The speed is the aircraft's own, changed as much as its type's changes with altitude, so wind doesn't matter.
- `filed_speed` is in `/data` but isn't used: it didn't make the predicted cruise speed better in 270 live climbs.

**STAR descents** (`star_descent.py`): `star_descent` has the `star` and the `crossings` ahead (`min_altitude` and/or
`max_altitude`), or is null, as for level aircraft. The aircraft keeps its rate, stays above the highest `min_altitude` ahead, and
descends faster if it would cross too high, up to `MAX_STAR_DESCENT_RATE_FPM`. A `min_altitude` that it is already well below while
descending doesn't count. Runway transitions are left out. These are guesses: a controller may
have given other altitudes.

**Headings** (`course.py`): `track`, the direction between the last positions, is compared with the route. The reported heading
isn't used, because of wind. The track must be steady for two updates, so that a turn at a fix doesn't count.

- Toward the next waypoint (`HEADING_DEGREES`): on the route. Toward a later one (`DIRECT_TO_DEGREES`): a direct to.
- Otherwise `on_heading` is true, and it is predicted straight ahead for `HEADING_PREDICTION_MINUTES`. This includes aircraft whose
  route we can't decode.
- Off the route while turning or just seen: straight ahead for `TURNING_PREDICTION_MINUTES`, so that it doesn't disappear.
- `route_deviation` has the `nm` from the route, the nearest point on it, and `next_waypoint`. It is null beyond
  `MAX_ROUTE_DEVIATION_NM`, and where the nearest part of the route wasn't decoded.

**Confidence:** alerts have `confidence`, `FIRM` or `MAYBE`, and `confidence_reasons`, a list of `{callsign, reason}` that is
empty when firm. MAYBE means that it depends on a guess: `UNKNOWN_DESCENT`, `CLIMBING_THROUGH`, `ABOVE_ASSIGNED_ALTITUDE`,
`STAR_DESCENT`, `STAR_DESCENT_DUE` (a level aircraft has to start down for its STAR before the conflict), `ON_HEADING`, or a
what-if. Except for a what-if, it is always FIRM if separation is lost in under `FIRM_CONFLICT_MINUTES`.
The IDS shows the reasons as text, so a new reason needs a change there too.

**Boundary:** the polygon comes from NASR `ARB_SEG` for `PROBE_ARTCC`, so it updates with each FAA cycle. The FAA publishes
a `LOW` and a `HIGH` polygon, which differ for ZDC along the New York side. It gives no altitude for the split, so
`HIGH_BOUNDARY_FLOOR_FT` (18,000 ft) is our choice. A missing boundary raises an error rather than probing nothing.
`is_inside_polygon` doesn't handle boundaries crossing the 180 degree meridian.

**Altitudes:** VATSIM reports true altitude, but aircraft at 18,000 ft and above fly pressure altitude. The probe
converts using each pilot's `qnh_i_hg` (`indicated_altitude`); without it, correctly separated aircraft look like conflicts. In the
output, `altitude` is as VATSIM reports it, while `p_altitude` and the `p_steps` altitudes are converted.

**Accuracy**, measured on 2026-12-27. Test changes to the prediction on events that they weren't tuned on.

- 17 recorded events, as flown: all 40 losses of separation had an alert, 33 of them at least 2 minutes ahead.
- 6 of them were never used for tuning. 8 minutes ahead, the typical error was 1.9 NM, 1,219 ft in climbs and 1,421 ft in descents.
- Those 6 by the rules of an FAA test (DOT/FAA/TC-TN-12/65), which counts what would happen without a controller:

| | Ours | FAA |
|---|---|---|
| Red alerts that were losses of separation | 24% | |
| Red and yellow together | 14% | 11% (best test version 20%) |
| Losses with a red alert, at any time | 94% | 92%, without late ones |
| ... at least 2 / 5 minutes ahead | 69% / 39% | |

`p_steps` is the predicted track. `p_latitude/p_longitude/p_altitude` is the position at conflict time for alerts, and the last
predicted position for non-alerts. VATSIM has no vertical speed, so it is 0 the first time a callsign is seen. History is kept for
10 minutes in `data/vertical_speed_data.json`.

## Route decoding: what it does and doesn't do

Positional logic in `core/flightplan_route.py`. Unknown tokens are skipped silently.

- Lookup order is fix, navaid, then `K` + airport ID. Non-`K` airports (`PHNL`, `CYYZ`) don't resolve.
  Fix/radial/distance (`AML270020`) is a magnetic radial. ERAM puts the position of the aircraft in this form in a route
  that a controller amends.
- SIDs and STARs that aren't current are replaced by the current revision (`CAPSS3` by `CAPSS4`), as many pilots file old ones.
- Repeated tokens are collapsed, because routes amended by a controller often end with the arrival already, and a repeat
  would stop the STAR from expanding.
- A SID expands only as the 2nd token and a STAR only as the 2nd-to-last, so **pass departure and arrival** to
  `/decode`. `KIAD JCOBY4 AGARD` does not expand the SID; `KIAD JCOBY4 AGARD KATL` does.
- Only procedure *transitions* are expanded. NASR `BODY` rows have no `TRANSITION_COMPUTER_CODE`, so they never
  match.
- **`POINT_SEQ` is not reliably in flight order.** The FAA reversed it between the March and October 2026 cycles,
  which made every SID and STAR decode backwards. Direction is worked out from the transition fix instead: a STAR
  transition starts there, a SID transition ends there. Don't go back to relying on the sort order.
- Fix and navaid names aren't unique worldwide, and only US data is loaded, so a foreign fix can resolve to a US
  navaid with the same name (`CON`).
- Airways are only those in the FAA data, so routes of other countries (`UL607`) are skipped. Where an ID has several rows
  (`V1` has contiguous US and Hawaii rows), the one with both fixes is used.

## Known issues

Found by reading and running the code on 2026-12-14. Remove entries as they are fixed.

- Startup needs NASR, PRD and VATSIM all reachable; any failure stops the app from starting.

## Development

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m uvicorn api:app --reload      # downloads FAA data at startup
.venv/Scripts/python -m unittest discover -s tests    # offline
```

**Without live data:** `python -m staging.run` runs the service on saved, generated traffic, with its own caches. It
downloads the FAA data only if `data/navdata.db` is missing. The IDS works with it as usual.

- `staging/traffic/` has `normal`, `busy` and `quiet`. Choose one with `python -m staging.run busy`, and start later in it with
  `--start <minutes>`.
- `python -m staging.generate <file.json.gz> --seed 2` makes more. The same seed gives the same traffic. Nobody separates the
  aircraft, so conflicts do happen.
- `traffic_model.json` is how aircraft move through ZDC: routes, types, climbs and descents. `build_model.py` made it from recorded events.
  Recordings have names and CIDs of pilots, so don't commit any.

Notes:

- `requirements.txt` is UTF-16. pip copes, but grep and some editors don't; keep the encoding in mind when editing.
- `httpx` isn't a dependency, so FastAPI's `TestClient` won't work without installing it.
- CI doesn't run the tests.
- Docker uses Python 3.11.

## Deployment

PRs to `master` or `next` get a Docker build check. Pushes to either publish
`ghcr.io/vzdc-artcc/conflict-probing:<branch>-latest` and `:<branch>-<sha7>`. **A push to `master` also
deploys**: it sets the image on `deployment/conflict-probing` (namespace `default`, DigitalOcean cluster).
`next` is not deployed by this workflow. The Kubernetes manifests are not in this repo.
