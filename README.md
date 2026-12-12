# Hospital Access: drive-time service areas for every US hospital

[![Data DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25108663.svg)](https://doi.org/10.5281/zenodo.25108663)

**Status: pilot (Michigan).** This repository tests whether the method and the free, automated
workflow work before the project expands state by state to the conterminous United States.

**Live map:** https://nareshkhanal.com.np/hospital-access/ (available after the first successful run)

For every hospital, this project computes the area from which it can be reached by car within
**10, 20, 30 … 120 minutes** (one-way, patient → hospital). Service areas of neighbouring hospitals
**overlap on purpose**, so you can see where people have a choice of hospitals and where one hospital is the only option.

The website answers two questions:

1. **Hospitals near me:** pick a place and a time (e.g. 30 min) and see every hospital you can reach, sorted by drive time.
2. **A hospital's service area:** pick a hospital and see its 10–120 minute areas, the residents inside each, and how much they overlap with other hospitals.

---

## This builds on the Michigan wood-markets paper

The method extends the network-based market-coverage and competition framework from:

> Khanal, N., Pokharel, R., GC, S., Shannon, E., Poudel, J., & Silver, E. (2026).
> Historical trends of market coverage and competition of various wood products in Michigan.
> *Journal of Forestry*. https://doi.org/10.1007/s44392-026-00107-7

In that study, drive-time **procurement zones** around wood-processing mills measured market coverage and competition.
Here the same logic is applied to hospitals:

| Michigan wood-markets paper | This project |
|---|---|
| Mills | Hospitals |
| Procurement zones (drive time from mill) | Service areas (drive time to hospital) |
| Timber volume inside a zone | Residents inside a service area |
| Overlapping zones = competition between mills | Overlapping areas = choice/competition between hospitals |
| Michigan, 1985–2023 | Michigan pilot → conterminous US, refreshed over time |

Michigan was chosen for the pilot because it is the study area of that paper.

---

## How it works (all free)

| Step | Tool / data | Script |
|---|---|---|
| 1. Hospital list | CMS *Hospital General Information*, geocoded with the U.S. Census Geocoder | `pipeline/hospitals.py` |
| 2. Road network | OpenStreetMap (Geofabrik extracts): the state + 270 km buffer, roads only | `pipeline/network.py` |
| 3. Grid + population | H3 hexagons (res 8, ~0.74 km²) crossed by a road; 2020 Census block population | `pipeline/grid.py` |
| 4. Routing engine | OSRM, car profile, in Docker | `pipeline/osrm.sh` |
| 5. Travel times | every hexagon → every hospital within 120 min | `pipeline/times.py` |
| 6. Service areas + statistics | polygons per hospital and band; residents; overlap | `pipeline/outputs.py` |
| 7. Website | static files for GitHub Pages (MapLibre + H3 in the browser) | `pipeline/site_data.py`, `web/` |

Everything runs on **GitHub Actions** (free for public repositories), **one state per day**
(`.github/workflows/run-state.yml`). If a state does not finish within one job (6-hour limit), the work done so far is
saved and the next day's run continues where it stopped. Outputs of each finished state are published as a
**GitHub Release** (`data-<state>-<version>`), and the website is rebuilt automatically.

**State borders.** Each hospital is processed once, with its own state, but its road network extends 270 km past the
border, so a Michigan hospital's area that reaches into Ohio or Ontario is complete. Results from different states are
simply stacked (same hexagon IDs everywhere); nothing has to be stitched together. Until a neighbouring state is done,
the map tells users up to what drive time the hospital list for their location is guaranteed complete.

Full method: [docs/METHODS.md](docs/METHODS.md)

---

## Setting it up (one time, about 15 minutes)

1. **Create a new public repository** on GitHub named `hospital-access` under `Nishani53`.
   It must be **public**: GitHub Actions minutes are free and unlimited only for public repositories.
2. **Upload these files.** Easiest with git:
   ```bash
   cd hospital-access          # the unzipped folder
   git init -b main
   git add .
   git commit -m "Hospital Access pilot (Michigan)"
   git remote add origin https://github.com/Nishani53/hospital-access.git
   git push -u origin main
   ```
   If you upload through the GitHub website instead, make sure the hidden `.github` folder is included
   (on a Mac, press **Cmd + Shift + .** in Finder to show hidden folders).
3. **Allow the workflow to save its progress:** *Settings → Actions → General → Workflow permissions →*
   **Read and write permissions** → Save.
4. **Turn on the website:** *Settings → Pages → Build and deployment → Source:* **GitHub Actions**.
   Because nareshkhanal.com.np is already the custom domain of `Nishani53.github.io`, the map will appear at
   **nareshkhanal.com.np/hospital-access/** automatically.
5. **Start the first run:** *Actions → Run next state → Run workflow*, type `michigan`, and click **Run workflow**.
   After that it runs by itself every day at 07:17 UTC.
6. **Check the result:** the run's log shows each step. When Michigan finishes, you will see a Release named
   `michigan v0.1-pilot`, `progress/status.json` will say `done`, and the map will be live.

The first run may need small fixes (it is the first time it meets real data). The log of each step says what failed.

---

## Outputs (per state, in the GitHub Release)

| File | What it contains |
|---|---|
| `times.parquet` | `cell, facility_id, minutes`: every hexagon–hospital pair within 120 min (the core dataset) |
| `cells.parquet` | hexagon ID, centre, 2020 residents |
| `service_areas.gpkg` | one polygon per hospital per band (cumulative: ≤10, ≤20 … ≤120 min), with statistics |
| `hospital_band_stats.csv` | per hospital and band: area (km²), residents, mean number of hospitals reachable (overlap) |
| `state_summary.json` | % of residents within 10…120 min of any hospital and of a hospital with an emergency department |
| `hospitals_<state>.csv` | hospitals used, with geocoding status and distance snapped to the road network |
| `cells_not_snapped.parquet` | hexagons dropped because their centre is > 1 km from a road |
| `run_metadata.tar.gz` | OSM data dates, extracts used, OSRM image digest, counts |

Read the core table in R or Python:

```r
library(arrow); t <- read_parquet("times.parquet")
```
```python
import pandas as pd; t = pd.read_parquet("times.parquet")
```

---

## Repository layout

```
config/settings.yml          all parameters (bands, buffer, grid resolution, speeds, versions)
config/states.yml            processing queue (pilot: Michigan only)
config/hospital_overrides.csv  manual fixes: wrong locations, campuses to exclude
pipeline/                    the 7 steps above + queue helper
web/                         the map (index.html, about.html, assets/)
.github/workflows/           daily pipeline + website deployment
progress/status.json         which states are done (updated by the workflow)
data/hospitals/              national hospital list (written by step 1)
docs/METHODS.md              detailed method, parameters, validation plan
docs/homepage-card.html      ready-to-paste card for nareshkhanal.com.np
tests/                       synthetic end-to-end test (no internet needed)
```

## Running locally

Needs Python 3.11+, Docker and `osmium-tool`.

```bash
pip install -r requirements.txt
python -m pipeline.hospitals
python -m pipeline.network --state michigan
python -m pipeline.grid --state michigan
bash pipeline/osrm.sh michigan all
python -m pipeline.times --state michigan
python -m pipeline.outputs --state michigan
python -m pipeline.queue mark --state michigan --status done
python -m pipeline.site_data --from-work
python -m http.server -d _site 8000        # open http://localhost:8000
```

Test without internet or Docker (fake hospitals, fake roads):

```bash
python tests/run_synthetic.py
```

## Manuscript analyses

After a state's pipeline run is finished, run **Actions → Run analysis** (state `michigan`). It produces
all manuscript tables and figures: validation against OpenTimes, sensitivity checks, capacity-adjusted
access (2SFCA), equity (ACS), hospital closures since 2015, and competition/overlap. Results go to
`results/<state>/` and to the release `results-<state>-<version>`. Details: [docs/ANALYSIS.md](docs/ANALYSIS.md).

## Expanding beyond the pilot

1. Check the Michigan results (see "Pilot checklist" in [docs/METHODS.md](docs/METHODS.md)).
2. Add states to `config/states.yml` in a "wave" order (e.g. Ohio, Indiana, Wisconsin, Illinois…), so neighbours finish close together.
3. Large states (Texas, California) may need more than one day; the workflow resumes automatically.

## Licences

- **Code:** MIT ([LICENSE](LICENSE)).
- **Data products** (travel times, service areas): derived from OpenStreetMap, so released under the
  **Open Database License (ODbL 1.0)**; see [DATA_LICENSE.md](DATA_LICENSE.md). Please credit
  "© OpenStreetMap contributors" and cite this project.
- CMS and Census inputs are U.S. government public data.

## Not for emergencies

This is a research and planning tool. Drive times are estimates for normal traffic. It does not show whether an
emergency department is open or on diversion. **In an emergency, call 911.**

## Citation

See [CITATION.cff](CITATION.cff). Please also cite the Michigan paper above when you use the method.

- **Data (Michigan, v0.2, ODbL):** Khanal, N. (2026). *Hospital drive-time service areas and access statistics for Michigan, USA*, v0.2. Zenodo. https://doi.org/10.5281/zenodo.25108663
- **Code (MIT):** archived on Zenodo from each GitHub release (DOI added after the v0.2.0 release).

## Contact

Naresh Khanal, School of Forest Resources, University of Maine, https://nareshkhanal.com.np/
