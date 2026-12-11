"""End-to-end test with synthetic data (no internet, no Docker, no real roads).

Builds a fake national hospital list (4 Michigan hospitals around Lansing plus 2 in Ohio
that stay 'unprocessed'), a fake grid with population, runs the travel-time step against
tests/mock_osrm.py, then the outputs and website steps, and checks the results.

Run from the repo root:  python tests/run_synthetic.py
Outputs go to tests/_tmp/ (deleted at the start of each run).
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import h3
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "_tmp"
if TMP.exists():
    shutil.rmtree(TMP)
(TMP / "work" / "michigan").mkdir(parents=True)

env = dict(os.environ,
           HA_WORK=str(TMP / "work"),
           HA_HOSPITALS=str(TMP / "hospitals_us.csv"),
           HA_PROGRESS=str(TMP / "status.json"),
           HA_SITE=str(TMP / "_site"),
           PYTHONPATH=str(ROOT))

# --- fake hospitals (real-looking coordinates, fake IDs) ---
H = pd.DataFrame([
    ["230001", "Test General Hospital", "1 Main St", "Lansing", "MI", "48933", "Acute Care Hospitals", "Yes", 42.7325, -84.5555],
    ["230002", "Test Critical Access", "2 Oak St", "Charlotte", "MI", "48813", "Critical Access Hospitals", "Yes", 42.5637, -84.8358],
    ["230003", "Test Psychiatric", "3 Elm St", "Okemos", "MI", "48864", "Psychiatric", "No", 42.7222, -84.4275],
    ["230004", "Test Jackson Medical", "4 Pine St", "Jackson", "MI", "49201", "Acute Care Hospitals", "Yes", 42.2459, -84.4013],
    ["360001", "Ohio Border Hospital", "5 Lake St", "Toledo", "OH", "43604", "Acute Care Hospitals", "Yes", 41.6528, -83.5379],
    ["369999", "Fake Neighbour Hospital", "7 Line Rd", "Borderville", "OH", "43600", "Acute Care Hospitals", "Yes", 42.70, -84.95],
    ["360002", "Ohio Far Hospital", "6 High St", "Columbus", "OH", "43215", "Acute Care Hospitals", "Yes", 39.9612, -82.9988],
], columns=["facility_id", "name", "address", "city", "state", "zip", "hospital_type", "emergency_services", "lat", "lon"])
H["county"] = None; H["phone"] = "555-0100"; H["ownership"] = "Test"; H["overall_rating"] = None
H["geocode_status"] = "Match"; H["exclude"] = False
H.to_csv(TMP / "hospitals_us.csv", index=False)

# --- fake grid: res-8 cells within ~45 km of Lansing, with fake population ---
centre = h3.latlng_to_cell(42.7325, -84.5555, 8)
cells = sorted(h3.grid_disk(centre, 50))  # ~7,600 cells, radius ~45 km
rng = np.random.default_rng(1)
ll = np.array([h3.cell_to_latlng(c) for c in cells])
pop = rng.poisson(30, len(cells))
# fake "state" = a box east of lon -84.85; cells west of it are "across the border" (no residents)
import geopandas as gpd
from shapely.geometry import box
gpd.GeoDataFrame(geometry=[box(-84.85, 42.2, -84.0, 43.2)], crs="EPSG:4326").to_file(TMP / "work" / "michigan" / "state.geojson", driver="GeoJSON")
instate = ll[:, 1] > -84.85
pop = np.where(instate, pop, 0)
pd.DataFrame({"cell": cells, "lat": ll[:, 0], "lon": ll[:, 1], "pop": pop, "in_state": instate}).to_parquet(TMP / "work" / "michigan" / "cells.parquet")
json.dump({"h3_resolution": 8, "cells": len(cells), "state_population_2020": int(pop.sum() * 1.02)},
          open(TMP / "work" / "michigan" / "grid_meta.json", "w"))

# --- point settings at the mock server ---
cfg_backup = (ROOT / "config" / "settings.yml").read_text()
(ROOT / "config" / "settings.yml").write_text(cfg_backup.replace("http://localhost:5000", "http://127.0.0.1:5055"))
srv = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_osrm.py"), "5055"])
time.sleep(1)


def step(*args):
    print("\n>>>", " ".join(args))
    subprocess.run([sys.executable, "-m", *args], cwd=ROOT, env=env, check=True)


try:
    # deadline in the past -> nothing should run, status incomplete (tests resume logic)
    step("pipeline.times", "--state", "michigan", "--deadline", str(time.time() - 1))
    st = json.load(open(TMP / "work" / "michigan" / "times_status.json"))
    assert st["complete"] is False and st["groups_done"] == 0, st
    step("pipeline.times", "--state", "michigan")
    st = json.load(open(TMP / "work" / "michigan" / "times_status.json"))
    assert st["complete"], st
    step("pipeline.outputs", "--state", "michigan")
    step("pipeline.queue", "mark", "--state", "michigan", "--status", "done")
    step("pipeline.site_data", "--from-work")
finally:
    srv.terminate()
    (ROOT / "config" / "settings.yml").write_text(cfg_backup)

# --- checks ---
t = pd.read_parquet(TMP / "work" / "michigan" / "times.parquet")
assert "360002" not in set(t["facility_id"]), "far hospital must not be reachable"
cells_df = pd.read_parquet(TMP / "work" / "michigan" / "cells.parquet")
nb = t[t["facility_id"] == "369999"]
assert len(nb) > 0, "border hospital must be routed"
assert nb["cell"].isin(set(cells_df.loc[cells_df["in_state"], "cell"])).all(), "border hospital only from in-state cells"
import geopandas as gpd
sa = gpd.read_file(TMP / "work" / "michigan" / "service_areas.gpkg")
assert "369999" not in set(sa["facility_id"]), "no service area for border hospitals"
assert t["minutes"].max() <= 120
summ = json.load(open(TMP / "work" / "michigan" / "state_summary.json"))
cov = [c["pct"] for c in summ["coverage_by_band"] if c["group"] == "any_hospital"]
only = [c["pct"] for c in summ["coverage_by_band"] if c["group"] == "any_hospital_in_state_only"]
assert all(a >= b for a, b in zip(cov, only)), "border hospitals can only add access"
print("border hospitals used:", summ["border_hospitals_used"], summ["border_hospitals_by_state"])
assert cov == sorted(cov), "coverage must grow with the band"
stats = pd.read_csv(TMP / "work" / "michigan" / "hospital_band_stats.csv")
for hid, g in stats.groupby("facility_id"):
    assert g.sort_values("band_min")["area_km2"].is_monotonic_increasing, hid
site = TMP / "_site" / "data"
hs = json.load(open(site / "hospitals.json"))
assert len(hs) == 6 and sum(h["border"] for h in hs) == 2, [ (h["id"],h["border"]) for h in hs]
lk = {}
for f in (site / "lookup").glob("*.json"):
    lk.update(json.load(open(f)))
some = next(iter(lk.values()))
assert len(some) % 2 == 1  # [complete_to, h, m, h, m, ...]
cus = [v[0] for v in lk.values()]
print(f"\nlookup cells: {len(lk):,}; complete_to range {min(cus)}-{max(cus)} min "
      f"(limited by the unprocessed Ohio hospitals)")
print("coverage (% residents within band, any hospital):", cov)
print("areas files:", len(list((site / 'areas').glob('*.json'))))
print("access hexes:", len(json.load(open(site / 'access.geojson'))['features']))
print("site size MB:", round(sum(f.stat().st_size for f in (TMP / '_site').rglob('*') if f.is_file()) / 1e6, 2))
print("\nALL CHECKS PASSED")
