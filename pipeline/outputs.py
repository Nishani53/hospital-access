"""Step 6: service areas and summary statistics for one state.

From times.parquet (cell, facility_id, minutes) this builds:

  service_areas.gpkg       one polygon per hospital per band (cumulative: 0-10, 0-20, ... 0-120 min)
  hospital_band_stats.csv  per hospital and band: area, residents, and overlap/competition
  state_summary.json       share of residents within each band of the nearest hospital
  hospitals_<state>.csv    hospitals processed, with their snap distance to the road network

Competition measure (as in Khanal et al. 2026, J. For.): for each cell inside a hospital's
band, count how many hospitals can be reached within the same band; report the mean.
A value of 1.0 means the hospital is the only one reachable in that band (no overlap).

Usage:  python -m pipeline.outputs --state michigan
"""
from __future__ import annotations

import argparse

import geopandas as gpd
import h3
import pandas as pd
from shapely.geometry import shape

from .common import load_hospitals, log, read_json, settings, state_dir, state_info, write_json


def cells_polygon(cells, tol):
    geo = h3.cells_to_h3shape(list(cells)).__geo_interface__
    g = shape(geo)
    return g.simplify(tol, preserve_topology=True) if tol else g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    args = ap.parse_args()
    cfg = settings()
    info = state_info(args.state)
    sdir = state_dir(args.state)
    bands = cfg["bands_min"]

    times = pd.read_parquet(sdir / "times.parquet")
    cells = pd.read_parquet(sdir / "cells.parquet")
    hosp = load_hospitals(info["usps"])
    hsnap = read_json(sdir / "hospital_snap.json", {})
    hosp["snap_m"] = hosp["facility_id"].map(hsnap)
    hosp.to_csv(sdir / f"hospitals_{args.state}.csv", index=False)
    far = hosp[hosp["snap_m"] > 300]
    if len(far):
        log.warning("%s hospitals snapped > 300 m from their location; check them:\n%s",
                    len(far), far[["facility_id", "name", "snap_m"]].to_string(index=False))

    pop = cells.set_index("cell")["pop"]
    area = {c: h3.cell_area(c, "km^2") for c in cells["cell"]}
    times["pop"] = times["cell"].map(pop).fillna(0)
    times["area"] = times["cell"].map(area)

    # how many hospitals each cell reaches within each band (for the overlap measure)
    reach_counts = {b: times[times["minutes"] <= b].groupby("cell").size() for b in bands}

    names = hosp.set_index("facility_id")["name"].to_dict()
    feats, stats = [], []
    for hid, g in times.groupby("facility_id"):
        for b in bands:
            gb = g[g["minutes"] <= b]
            if gb.empty:
                continue
            overlap = reach_counts[b].reindex(gb["cell"]).to_numpy()
            w = gb["pop"].to_numpy()
            rec = {
                "facility_id": hid, "name": names.get(hid), "band_min": b,
                "cells": len(gb), "area_km2": round(float(gb["area"].sum()), 1),
                "residents_in_state": int(w.sum()),
                "mean_hospitals_reachable": round(float(overlap.mean()), 2),
                "mean_hospitals_reachable_popw": round(float((overlap * w).sum() / w.sum()), 2) if w.sum() else None,
            }
            stats.append(rec)
            feats.append({**rec, "geometry": cells_polygon(gb["cell"], cfg["simplify_deg"])})
        log.info("service areas: %s", names.get(hid, hid))

    gdf = gpd.GeoDataFrame(feats, crs="EPSG:4326")
    gdf.to_file(sdir / "service_areas.gpkg", layer="service_areas", driver="GPKG")
    pd.DataFrame(stats).to_csv(sdir / "hospital_band_stats.csv", index=False)

    # nearest-hospital access for residents (any hospital; hospitals with an emergency department)
    er_ids = set(hosp.loc[hosp["emergency_services"].astype(str).str.lower().isin(["yes", "true", "y"]), "facility_id"])
    nearest = times.groupby("cell")["minutes"].min()
    nearest_er = times[times["facility_id"].isin(er_ids)].groupby("cell")["minutes"].min()
    grid_meta = read_json(sdir / "grid_meta.json", {})
    total = grid_meta.get("state_population_2020") or int(cells["pop"].sum())
    coverage = []
    for b in bands:
        coverage.append({
            "band_min": b,
            "residents_any_hospital": int(pop.reindex(nearest[nearest <= b].index).sum()),
            "residents_er_hospital": int(pop.reindex(nearest_er[nearest_er <= b].index).sum()),
        })
    for c in coverage:
        c["pct_any_hospital"] = round(100 * c["residents_any_hospital"] / total, 2)
        c["pct_er_hospital"] = round(100 * c["residents_er_hospital"] / total, 2)

    write_json(sdir / "state_summary.json", {
        "state": info["name"], "usps": info["usps"], "version": cfg["version"],
        "hospitals": len(hosp),
        "hospitals_with_emergency_services": len(er_ids),
        "hospital_types": hosp["hospital_type"].value_counts().to_dict(),
        "state_population_2020": total,
        "coverage_by_band": coverage,
        "note": ("Counts use only hospitals located in this state. Residents near the border may be "
                 "closer to a hospital in a neighbouring state, so these shares are a lower bound "
                 "until the neighbouring states are processed."),
        "network": read_json(sdir / "network_meta.json", {}),
        "grid": grid_meta,
        "times": read_json(sdir / "times_status.json", {}),
    })
    log.info("outputs written for %s", info["name"])


if __name__ == "__main__":
    main()
