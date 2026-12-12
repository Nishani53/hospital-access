# Zenodo: text for the data record (copy and paste into the upload form)

**Resource type:** Dataset

**Title:**
Hospital drive-time service areas and access statistics for Michigan, USA (2020 population, OpenStreetMap road network), v0.2

**Creators:**
Khanal, Naresh. Affiliation: School of Forest Resources, University of Maine. Add your ORCID if you have one.

**Description:**

Drive times from every populated location in Michigan to every hospital that Michigan residents can reach,
including hospitals in neighbouring states (Ohio, Indiana, Illinois, Wisconsin, Minnesota, Pennsylvania, New York).
Canadian hospitals are not included.

- **Grid:** Michigan is covered by H3 hexagons at resolution 8 (about 0.74 km² each).
- **Population:** 2020 Census block populations are assigned to the hexagons. Residents in a hexagon without a drivable road are moved to the nearest hexagon that has one.
- **Routing:** travel times are car times on the OpenStreetMap road network, computed with OSRM using free-flow speeds. A trip runs from the patient to the hospital (one way).
- **Hospitals:** taken from the CMS Hospital General Information file.

**Files**

| File | Contents |
|---|---|
| `times.parquet` | Travel time (minutes) from each hexagon to each reachable hospital. |
| `cells.parquet` | Hexagon attributes: population, in-state flag, snapping distance. |
| `service_areas.gpkg` | Service-area polygons for each in-state hospital, in drive-time bands of 10–120 minutes. Service areas overlap. |
| `hospital_band_stats.csv` | Statistics for each hospital and band. |
| `coverage_by_band.csv` | Statewide coverage for each hospital group and band. |
| `state_summary.json` | Headline numbers. |
| `hospitals_michigan.csv` | The hospitals used, with coordinates. |
| `cells_not_snapped.parquet` | Diagnostics. |
| `pop_moved_to_road_cell.parquet` | Diagnostics. |
| `pop_without_road_access.parquet` | Diagnostics. |
| `run_metadata.tar.gz` | Configuration, software versions and logs for the run. |
| `results-michigan-v0.2-michigan.zip` | The manuscript tables and figures. |

**What the manuscript tables and figures cover**
- Validation against OpenTimes.
- Sensitivity to spatial aggregation and congestion.
- Equity by subgroup.
- Bed capacity, using the enhanced two-step floating catchment area method (E2SFCA).
- Hospital closures since 2015.

Closure decisions were checked by hand; see `config/closures_review.csv` in the code repository.

The method extends the market-coverage approach of Khanal et al. (2026, Journal of Forestry, https://doi.org/10.1007/s44392-026-00107-7).

- **Interactive map:** https://nareshkhanal.com.np/hospital-access/
- **Code:** https://github.com/Nishani53/hospital-access

**Not for emergency use.** In an emergency, call 911.

**Licence:** Open Database License (ODbL) v1.0
(in Zenodo's licence box, search "Open Data Commons Open Database License").

**Attribution:** "Travel times © Hospital Access project (Naresh Khanal), based on © OpenStreetMap contributors."
CMS and U.S. Census Bureau inputs are U.S. government works in the public domain.

**Keywords:**
hospital access; drive time; service area; spatial accessibility; E2SFCA; rural health; hospital closures; OpenStreetMap; OSRM; H3; Michigan

**Publication date:** the day you publish

**Version:** v0.2-michigan

**Language:** English

**Related works** (the "Related works" section of the form):

| Relation | Identifier | Scheme | Resource type |
|---|---|---|---|
| Is derived from / References | 10.1007/s44392-026-00107-7 | DOI | Publication / Journal article |
| Is supplemented by | https://github.com/Nishani53/hospital-access | URL | Software |
| Is documented by | https://nareshkhanal.com.np/hospital-access/ | URL | Other |
| Is supplemented by | (code DOI from step 9) | DOI | Software |
