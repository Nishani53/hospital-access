"""End-to-end test of the manuscript analyses with synthetic data (no internet, no Docker).

1. runs tests/run_synthetic.py to create fake pipeline outputs (tests/_tmp/work/michigan)
2. writes fake outside data (blocks, urban areas, ACS, OpenTimes, Provider of Services, boundaries)
3. runs the routing checks against tests/mock_osrm.py, then all tables and figures
4. checks that every table and figure exists and nothing failed

Run from the repo root:  python tests/run_analysis_synthetic.py
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "_tmp"
subprocess.run([sys.executable, str(ROOT / "tests" / "run_synthetic.py")], check=True, cwd=ROOT,
               stdout=subprocess.DEVNULL)

os.environ.update(HA_WORK=str(TMP / "work"), HA_HOSPITALS=str(TMP / "hospitals_us.csv"),
                  HA_PROGRESS=str(TMP / "status.json"), HA_RELEASES=str(TMP / "work"),
                  HA_RESULTS=str(TMP / "results"))
sys.path.insert(0, str(ROOT))

import geopandas as gpd  # noqa: E402
import h3  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from shapely.geometry import Point, box  # noqa: E402

cache = TMP / "work" / "analysis" / "_cache"
cache.mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(7)
rel = TMP / "work" / "michigan"
cells = pd.read_parquet(rel / "cells.parquet")
hosp = pd.read_csv(rel / "hospitals_michigan.csv", dtype={"facility_id": str})

# --- blocks: 3 per populated cell, jittered, grouped into tracts by res-6 parent ---
pc = cells[cells["pop"] > 0]
rows = []
for cell, la, lo, p in zip(pc["cell"], pc["lat"], pc["lon"], pc["pop"]):
    t6 = h3.cell_to_parent(cell, 6)
    tract = "26001" + str(int(t6, 16) % 1000000).zfill(6)
    for k in range(3):
        rows.append({"geoid": tract + f"{len(rows) % 10000:04d}", "pop": max(1, int(p // 3)),
                     "lat": la + rng.normal(0, 0.002), "lon": lo + rng.normal(0, 0.002)})
blk = pd.DataFrame(rows)
blk["tract"] = blk["geoid"].str[:11]
blk["county"] = np.where(blk["lon"] > -84.5, "26001", "26003")
blk["geoid"] = blk["county"] + blk["geoid"].str[5:]
blk["tract"] = blk["geoid"].str[:11]
blk.to_parquet(cache / "blocks_26.parquet", index=False)
for f in ["39", "18", "17", "55", "27"]:
    nb = pd.DataFrame({"geoid": ["39001000100" + "0001"], "pop": [500], "lat": [42.70], "lon": [-84.95],
                       "tract": ["39001000100"], "county": ["39001"]})
    nb.to_parquet(cache / f"blocks_{f}.parquet", index=False)

# --- urban area: 12 km around Lansing ---
ua = gpd.GeoDataFrame(geometry=[Point(-84.5555, 42.7325).buffer(0.12)], crs="EPSG:4326")
ua.to_parquet(cache / "urban_areas.parquet")

# --- tract centroids, ACS ---
tc = blk.groupby("tract").apply(lambda g: pd.Series({"pop": g["pop"].sum(), "lat": np.average(g["lat"], weights=g["pop"]),
                                                     "lon": np.average(g["lon"], weights=g["pop"])}), include_groups=False).reset_index()
tc.to_parquet(cache / "tract_centroids_26.parquet", index=False)
n = len(tc)
acs = pd.DataFrame({"tract": tc["tract"], "pop_total": tc["pop"], "age65": tc["pop"] * rng.uniform(.1, .3, n),
                    "pov_universe": tc["pop"], "below_poverty": tc["pop"] * rng.uniform(.05, .3, n),
                    "hh_total": tc["pop"] / 2.4, "hh_no_vehicle": tc["pop"] / 2.4 * rng.uniform(0, .15, n),
                    "ins_universe": tc["pop"], "uninsured": tc["pop"] * rng.uniform(0, .1, n),
                    "race_universe": tc["pop"], "nh_white": tc["pop"] * rng.uniform(.5, .95, n),
                    "median_income": rng.uniform(30000, 120000, n)})
acs.to_parquet(cache / "acs_2023_26.parquet", index=False)

# --- OpenTimes: all tract pairs, mock-like times with noise ---
from pipeline.common import haversine_km  # noqa: E402
o = tc.merge(tc, how="cross", suffixes=("_o", "_d"))
o = o[o["tract_o"] != o["tract_d"]]
km = haversine_km(o["lat_o"].to_numpy(), o["lon_o"].to_numpy(), o["lat_d"].to_numpy(), o["lon_d"].to_numpy())
pd.DataFrame({"origin": o["tract_o"].to_numpy(), "dest": o["tract_d"].to_numpy(),
              "minutes": km * 1.3 + rng.normal(0, 1.5, len(o)).clip(-3, 3)}).to_parquet(cache / "opentimes_26.parquet", index=False)

# --- Provider of Services: current hospitals + one closure + one CCN change + one opening ---
pos = pd.DataFrame({"ccn": hosp["facility_id"], "category": "01",
                    "subtype": np.where(hosp["hospital_type"].str.contains("Critical"), "11", "01"),
                    "name": hosp["name"], "address": hosp["address"], "city": hosp["city"], "state": hosp["state"],
                    "zip": "48933", "beds_certified": rng.integers(25, 400, len(hosp)).astype(float),
                    "beds_total": np.nan, "term_code": "00", "term_date": pd.NaT,
                    "start_date": pd.Timestamp("1990-01-01"), "active": True})
pos.loc[pos["ccn"] == "230004", "start_date"] = pd.Timestamp("2020-06-01")      # opened after the baseline
extra = pd.DataFrame([
    {"ccn": "230900", "category": "01", "subtype": "01", "name": "Old Rural Hospital", "address": "9 Farm Rd",
     "city": "Eaton Rapids", "state": "MI", "zip": "48827", "beds_certified": 40.0, "beds_total": np.nan,
     "term_code": "01", "term_date": pd.Timestamp("2019-03-31"), "start_date": pd.Timestamp("1970-01-01"), "active": False},
    {"ccn": "230901", "category": "01", "subtype": "01", "name": "Test General (old CCN)", "address": "1 Main St",
     "city": "Lansing", "state": "MI", "zip": "48933", "beds_certified": 300.0, "beds_total": np.nan,
     "term_code": "02", "term_date": pd.Timestamp("2017-01-01"), "start_date": pd.Timestamp("1960-01-01"), "active": False},
])
pd.concat([pos, extra], ignore_index=True).to_parquet(cache / "pos_hospitals.parquet", index=False)
GEO = {"230900": (42.5170, -84.6560), "230901": (42.7326, -84.5556)}

# --- boundaries ---
st = gpd.GeoDataFrame({"STUSPS": ["MI", "OH"], "STATEFP": ["26", "39"], "NAME": ["Michigan", "Ohio"]},
                      geometry=[box(-84.85, 42.2, -84.0, 43.2), box(-85.3, 41.6, -84.85, 43.2)], crs="EPSG:4326")
st.to_parquet(cache / "states_500k.parquet")
co = gpd.GeoDataFrame({"STATEFP": ["26", "26"], "COUNTYFP": ["001", "003"], "NAME": ["East", "West"]},
                      geometry=[box(-84.5, 42.2, -84.0, 43.2), box(-84.85, 42.2, -84.5, 43.2)], crs="EPSG:4326")
co.to_parquet(cache / "counties_500k.parquet")

# --- mock OSRM + run ---
cfg_path = ROOT / "config" / "settings.yml"
cfg_backup = cfg_path.read_text()
cfg_path.write_text(cfg_backup.replace("http://localhost:5000", "http://127.0.0.1:5056"))
srv = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_osrm.py"), "5056"])
time.sleep(1)
try:
    import pipeline.hospitals as PH  # noqa: E402

    PH.geocode_batch = lambda df, bm, chunk=1000: pd.DataFrame(
        [{"facility_id": f, "lat": GEO[f][0], "lon": GEO[f][1], "geocode_status": "Match"} for f in df["facility_id"]])
    from analysis import figures, route_checks, stats  # noqa: E402

    for step in (route_checks.engine_validation, route_checks.aggregation_check, route_checks.closures):
        step("michigan")
    stale = TMP / "results" / "michigan" / "tables"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "FAILED_old_step.txt").write_text("from an earlier run")
    c = stats.run("michigan")
    figures.main(c)
finally:
    srv.terminate()
    cfg_path.write_text(cfg_backup)

res = TMP / "results" / "michigan"
failed = list(res.rglob("FAILED_*"))
for f in failed:
    print("----", f.name, "\n", f.read_text()[-1500:])
assert not failed, "some tables or figures failed"
tables = sorted(p.name for p in (res / "tables").glob("*.csv"))
figs = sorted(p.name for p in (res / "figures").glob("*.png"))
print("tables:", tables)
print("figures:", figs)
assert len(tables) >= 16 and len(figs) == 9, (len(tables), len(figs))
cl = pd.read_csv(res / "tables" / "T6_closed_hospitals.csv", dtype={"facility_id": str})
assert set(cl.loc[cl["same_site_as_current"], "facility_id"]) == {"230901"}, "CCN change must be detected"
assert cl.set_index("facility_id").loc["230900", "decision"] == "unreviewed", "unreviewed closures are flagged"
assert bool(cl.set_index("facility_id").loc["230900", "used_as_closure"]), "unreviewed closures are still counted"
print((res / "summary.md").read_text())
print("ALL ANALYSIS CHECKS PASSED")
