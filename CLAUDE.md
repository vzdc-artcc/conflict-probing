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
| `GET /config` | none | Every constant in `config.py` |

`/prd` matches FAA 3-letter IDs (`IAD`); `KIAD` returns `[]`. `/decode` is the opposite: airports need the
`K` prefix, and input must be uppercase.

## Layout

- `api.py`: app, startup, background threads, `/data` caching
- `config.py`: all tunables, file paths and URLs. There are no env vars. Anything added here shows up in `/config`
- `conflict_probing.py`: the probe pipeline
- `core/`: VATSIM fetch, route expansion, current-segment matching, position prediction, collision check
- `utils/faa.py`: NASR/PRD downloads (`refresh_navdata`) and the fix/airway/procedure/PRD/ATC lookups
- `utils/navdb.py`: the SQLite store: CSV loading, column types, indexes, the shared read connection
- `utils/great_circle.py`: spherical geometry (nautical miles, degrees)
- `utils/vertical_speed.py`: derives vertical speed from altitude history
- `data/`: generated at runtime and gitignored (`navdata.db`, `cache.json`, `vertical_speed_data.json`). Paths are
  relative, so run from the repo root

## Data sources and refresh

| Source | Used for | Refresh |
|---|---|---|
| VATSIM v3 feed | live aircraft | on demand via `/data`, when older than `REPEAT_TIME` (15 s) |
| FAA NASR 28-day CSV zip | fixes, navaids, airports, airways, SIDs, STARs, ATC facilities | startup, and nightly at local midnight |
| FAA PRD `prefroutes_db.csv` | preferred routes | same as NASR, plus a 7-day loop |

- NASR: tries today's date and walks back up to 28 days until a zip exists, then loads only
  `NASR_REQUIRED_FILES`. Downloads are streamed to a temporary file and into `data/navdata.db`.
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

1. Fetch pilots with a flight plan, excluding VFR, inside the ZDC lat/lon box and at or above 10,000 ft.
2. Expand `departure route arrival` to coordinates.
3. Find the first route segment within 10 NM of the aircraft. Aircraft with no match are **dropped from the
   output entirely**, so they appear in neither `alerts` nor `non_alerts`.
4. Step 0 to 20 minutes ahead in 0.8-minute steps, flying current heading to the next waypoint and then the
   route. Altitude is extrapolated from vertical speed, capped at filed cruise for climbs.
5. Compare all pairs at each step. RED is < 5 NM and < 750 ft; YELLOW is < 12 NM and < 1000 ft. Both
   aircraft's off-route deviations are subtracted from lateral distance, which makes it deliberately
   conservative.
6. Keep one conflict per callsign: highest severity, then earliest.

In the output, `p_steps` is the predicted track. `p_latitude/p_longitude/p_altitude` is the position at
conflict time for alerts, and the last predicted position for non-alerts. VATSIM has no vertical speed, so it
is 0 the first time a callsign is seen. History is kept for 10 minutes in `data/vertical_speed_data.json`.

## Route decoding: what it does and doesn't do

Positional logic in `core/flightplan_route.py`. Unknown tokens are skipped silently.

- Lookup order is fix, navaid, then `K` + airport ID. Non-`K` airports (`PHNL`, `CYYZ`) don't resolve.
  Fix/radial/distance (`AML270020`) works, but treats the radial as true, with no magnetic variation.
- A SID expands only as the 2nd token and a STAR only as the 2nd-to-last, so **pass departure and arrival** to
  `/decode`. `KIAD JCOBY4 AGARD` does not expand the SID; `KIAD JCOBY4 AGARD KATL` does.
- Only procedure *transitions* are expanded. NASR `BODY` rows have no `TRANSITION_COMPUTER_CODE`, so they never
  match.
- **`POINT_SEQ` is not reliably in flight order.** The FAA reversed it between the March and October 2026 cycles,
  which made every SID and STAR decode backwards. Direction is worked out from the transition fix instead: a STAR
  transition starts there, a SID transition ends there. Don't go back to relying on the sort order.
- Fix and navaid names aren't unique worldwide, and only US data is loaded, so a foreign fix can resolve to a US
  navaid with the same name (`CON`).
- Airways match only `J/V/Q/T` + digits; `Y`, `L`, `M` etc. are skipped. Where an ID has several rows (`V1`
  has contiguous US and Hawaii rows), the first is used.

## Known issues

Found by reading and running the code on 2026-12-14. Remove entries as they are fixed.

- Startup needs NASR, PRD and VATSIM all reachable; any failure stops the app from starting.
- `predict_lat_long_alt` raises on a missing or non-numeric filed altitude, so one bad flight plan fails the
  whole refresh. `FL350` is also misparsed (string repetition), which disables the cruise cap.
- The VATSIM request has no timeout. A hang would hold `update_lock` and stop all later refreshes.
- The last `p_steps` entry is always null with no `mins` key: 26 slots are allocated, but float accumulation
  ends the loop after 25.

## Development

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m uvicorn api:app --reload      # downloads FAA data at startup
.venv/Scripts/python -m unittest discover -s tests    # offline
```

- `requirements.txt` is UTF-16. pip copes, but grep and some editors don't; keep the encoding in mind when editing.
- `httpx` isn't a dependency, so FastAPI's `TestClient` won't work without installing it.
- Tests cover navdata loading, lookups and memory retention, not the probe itself. CI doesn't run them.
- Docker uses Python 3.11.

## Deployment

PRs to `master` or `next` get a Docker build check. Pushes to either publish
`ghcr.io/vzdc-artcc/conflict-probing:<branch>-latest` and `:<branch>-<sha7>`. **A push to `master` also
deploys**: it sets the image on `deployment/conflict-probing` (namespace `default`, DigitalOcean cluster).
`next` is not deployed by this workflow. The Kubernetes manifests are not in this repo.
