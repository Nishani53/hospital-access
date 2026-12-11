# Methods

Version `v0.2-michigan`. All parameters are in `config/settings.yml`; changing any of them requires a new version.

## 1. Conceptual basis

The project applies the network-based market-coverage framework of Khanal et al. (2026, *Journal of Forestry*,
https://doi.org/10.1007/s44392-026-00107-7) to hospitals. In the wood-markets study, each mill's procurement zone
is the area within a given drive time of the mill, and overlapping zones indicate competition for the same supply.
Here, each hospital's **service area** is the area from which the hospital can be reached within a given drive time,
and overlapping areas indicate where residents can choose between hospitals (equivalently, where hospitals compete
for the same patients).

Differences from the wood-markets application:

- Direction of travel is **patient → hospital** (one-way). Wood moves mill-ward too, so the logic is the same.
- Bands are fixed at 10-minute steps from 10 to 120 min.
- The grid is a national hexagon grid (H3) instead of a raster, so results from different states align exactly.

## 2. Data

| Input | Source | Notes |
|---|---|---|
| Hospitals | CMS Provider Data, *Hospital General Information* (dataset `xubh-q36u`) | Facility ID (CCN), name, address, type, ownership, emergency services. Refreshed every 30 days. |
| Hospital locations | U.S. Census Geocoder, batch API, benchmark `Public_AR_Current` | Match / Tie accepted; No_Match left without coordinates and listed in `hospitals_us.csv` for manual fixing. |
| Roads | OpenStreetMap via Geofabrik extracts (US states, Canadian provinces, Mexico) | Clipped to the state + 270 km buffer; filtered to `highway=*`, `route=ferry`, turn restrictions. |
| Population | 2020 Census TIGER/Line `TABBLOCK20` (`POP20`, internal point) | Block population assigned to the hexagon containing the block's internal point. |

## 2b. Study design choices (Michigan manuscript)

- **Study population:** Michigan residents (2020 Census blocks). Percentages use the full state
  population as the denominator; residents without road access count as not covered.
- **Destinations:** all CMS hospitals in Michigan, **plus hospitals in neighbouring states**
  (Ohio, Indiana, Illinois, Wisconsin, Minnesota) whose straight-line distance to the Michigan
  boundary is within *R* = 260 km. Michigan residents are routed to them, so access near the
  border is complete. Service areas are computed only for Michigan hospitals. Results are also
  reported for Michigan hospitals only (`any_hospital_in_state_only`) to show the border effect.
- **Canada:** Canadian roads are excluded from the routing network and Canadian hospitals are
  not destinations. US residents rarely use Canadian hospitals (border crossing, insurance), and
  OSRM cannot model border-crossing delays. This can be relaxed as a sensitivity analysis
  (`include_canada: true`).
- **Hospital groups:** from the CMS hospital type: general acute (Acute Care Hospitals), critical
  access, children's, psychiatric, federal (VA/DoD), other. Main access results are reported for
  (a) any hospital, (b) general acute incl. critical access, (c) (b) with an emergency department.

## 3. Grid

- H3 resolution 8 (mean area ≈ 0.74 km², edge ≈ 0.46 km).
- A hexagon is kept only if a drivable OSM road node lies inside it
  (`motorway … residential, living_street, service, road`; tracks and paths excluded) **and** its centre is within
  the straight-line reach *R* of at least one hospital of the state, where *R* = 120 min × 130 km/h / 60 = 260 km.
- Hexagons whose centre snaps to a road more than 1,000 m away are dropped (`cells_not_snapped.parquet`).
- Residents whose hexagon has no drivable road are moved to the nearest hexagon that has one
  (searching up to 6 rings, about 5 km); the number moved and the population-weighted distance
  are reported in `grid_meta.json`. Residents with no road hexagon within that distance (e.g.
  islands without a car ferry) are reported as without road access.
- `in_state` marks hexagons inside the state (1 km shoreline tolerance) or with residents.

## 4. Travel times

- Engine: OSRM (Docker image recorded in `run_metadata`), default **car** profile, Multi-Level Dijkstra.
- Free-flow speeds from OSM `maxspeed` tags or road-class defaults in the car profile. No traffic, weather or time of day.
- For each group of nearby hexagons (H3 parent, res 5), OSRM `table` requests give durations from every hexagon to
  every hospital whose straight-line distance is within *R* plus the group radius.
- Only pairs with *t* ≤ 120 min are stored: `times.parquet (cell, facility_id, minutes)`.
- The hospital's own snapping distance is stored (`snap_m`); hospitals snapping > 300 m from their geocoded location
  are flagged in the run log for manual checking.

## 5. Service areas and statistics

For hospital *h* and band *b* ∈ {10, 20, …, 120}:

- Service area *A(h, b)* = union of hexagons *c* with *t(c, h) ≤ b* (cumulative bands), dissolved and simplified
  (tolerance 0.0008°, about 80 m) for the web. The full-resolution hexagon set is always recoverable from `times.parquet`.
- Area = Σ H3 cell area (km²).
- Residents = Σ population of hexagons in *A(h, b)* (residents of processed states only).
- **Overlap / competition index**:

  *O(h, b)* = (1 / |A(h, b)|) Σ_{c ∈ A(h, b)} N(c, b),  where *N(c, b)* = number of hospitals reachable from *c* within *b*.

  *O* = 1 means the hospital is the only one reachable anywhere in its band; larger values mean more overlap.
  A population-weighted version is also reported.

State-level access: the share of residents whose nearest hospital (any type, and with an emergency department) is within each band.

## 6. Processing state by state, and borders

- Each hospital is routed exactly once, in the run of the state where it is located.
- The road network for that run extends 270 km beyond the state boundary (≥ *R*), so every service area is complete,
  including the parts in neighbouring states or Canada.
- Hexagon IDs are global, so outputs from different states are combined by stacking rows; no geometric merging is needed.
- **Completeness bound for users:** before a neighbouring state is processed, its hospitals are missing from the lookup.
  For each hexagon the website stores `complete_to = (d_min − 6 km) / 130 km/h`, where *d_min* is the straight-line
  distance to the nearest unprocessed hospital (6 km covers the res-6 parent used to compute it). Because no road trip can
  be shorter than this, the hospital list for that hexagon is guaranteed complete up to `complete_to` minutes.
- State summaries are lower bounds for residents near borders until neighbouring states are done.

## 7. Automation

- `.github/workflows/run-state.yml` runs daily at 07:17 UTC on a free standard runner (4 CPU, 16 GB RAM, 14 GB disk).
- The job stops starting new work 40 min before its time budget, saves finished groups to the Actions cache, and the
  next day's run resumes.
- When a state finishes, its outputs are published as a Release `data-<state>-<version>`, `progress/status.json` is
  updated, and the website is rebuilt from all finished states.
- Each run records the OSM data dates, Geofabrik extracts, OSRM image digest, and counts.

## 8. Pilot checklist (Michigan)

Before adding more states, check:

1. **Hospital locations.** Open `hospitals_michigan.csv` in the release: any `No_Match` geocodes? Any `snap_m` > 300 m?
   Fix with `config/hospital_overrides.csv`.
2. **Multi-campus hospitals.** Some CCNs cover several campuses. Decide whether to add campuses manually.
3. **Islands and ferries.** Mackinac Island (no cars), Beaver Island, Drummond Island (car ferry): check how they appear.
4. **Upper Peninsula / Mackinac Bridge.** Check that 60–120 min areas cross the bridge sensibly.
5. **Validation.** Compare a random sample of OSRM times with (a) OpenTimes tract-to-tract times
   (https://opentimes.org, free) and (b) a small hand-checked sample. Report median ratio and agreement at 30/60 min.
6. **Run time and size.** Use the run log to estimate time per state and website size before scaling up.
7. **Comparison with the paper's framework.** Check that overlap patterns (urban clusters vs. single-hospital rural areas)
   look like the mill-coverage patterns in Khanal et al. (2026).

## 9. Known limitations

Free-flow times (optimistic in congestion); no ED status or service lines; OSM errors (private/seasonal roads);
passenger-only ferry islands not covered; one location per CCN; no air transport; Canadian hospitals and roads
excluded; residents counted only in processed states; neighbouring-state hospitals have no service areas of their own.

## 10. Possible publications

1. **Data descriptor** (e.g. *Scientific Data*, *Data in Brief*) or software paper (*JOSS*): the open, versioned
   national dataset and pipeline.
2. **Analysis papers**: rural–urban access gaps; overlap/competition and hospital closures; change over time as the
   dataset is refreshed; specialty subsets (obstetrics, trauma, critical access).
