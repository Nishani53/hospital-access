"""Step 6: service areas and summary statistics for one state.

From times.parquet (cell, facility_id, minutes) this builds:

  service_areas.gpkg       one polygon per hospital per band (cumulative: 0-10, 0-20, ... 0-120 min)
  hospital_band_stats.csv  per hospital and band: area, residents, and overlap/competition
  state_summary.json       share of residents within each band of the nearest hospital
  hospitals_<state>.csv    hospitals routed (in-state and border hospitals), with snap distance
  coverage_by_band.csv     residents within each band of the nearest hospital, by hospital group

Residents are the state's 2020 Census population. Hospitals in neighbouring states within
reach count as destinations for them (include_border_hospitals), so access near the border
is complete; service areas are made only for the state's own hospitals.

Competition measure (as in Khanal et al. 2026, J. For.): for each cell inside a hospital's
band, count how many hospitals can be reached within the same band; report the mean.
A value of 1.0 means the hospital is the only one reachable in that band (no overlap).
The mean is taken over the state's own hexagons, where all hospitals (incl. border ones) are counted.

Usage:  python -m pipeline.outputs --state michigan
"""
from __future__ import annotations

import argparse

import geopandas as gpd
import h3
import pandas as pd
from shapely.geometry import shape

from .common import destination_hospitals, log, read_json, settings, state_dir, state_info, write_json

# hospital groups for the access tables (category from CMS hospital type, see common.CATEGORY)
GROUPS = {
    "any_hospital": lambda h: pd.Series(True, index=h.index),
    "general_acute_incl_cah": lambda h: h["category"].isin(["general_acute", "critical_access"]),
    "general_acute_with_er": lambda h: h["category"].isin(["general_acute", "critical_access"]) & h["er"],
    "any_hospital_in_state_only": lambda h: h["in_state"],
}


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
    if "in_state" not in cells:
        cells["in_state"] = cells["pop"] > 0
    hosp = destination_hospitals(args.state, cfg)
    hsnap = read_json(sdir / "hospital_snap.json", {})
    hosp["snap_m"] = hosp["facility_id"].map(hsnap)
    hosp.to_csv(sdir / f"hospitals_{args.state}.csv", index=False)
    far = hosp[hosp["snap_m"] > 300]
    if len(far):
        log.warning("%s hospitals snapped > 300 m from their location; check them:\n%s",
                    len(far), far[["facility_id", "name", "state", "snap_m"]].to_string(index=False))

    pop = cells.set_index("cell")["pop"]
    instate = set(cells.loc[cells["in_state"], "cell"])
    area = {c: h3.cell_area(c, "km^2") for c in cells["cell"]}
    times["pop"] = times["cell"].map(pop).fillna(0)
    times["area"] = times["cell"].map(area)
    times["in_state_cell"] = times["cell"].isin(instate)

    # hospitals reachable from each in-state cell within each band (all destinations count)
    t_in = times[times["in_state_cell"]]
    reach_counts = {b: t_in[t_in["minutes"] <= b].groupby("cell").size() for b in bands}

    own = set(hosp.loc[hosp["in_state"], "facility_id"])
    names = hosp.set_index("facility_id")["name"].to_dict()
    feats, stats = [], []
    for hid, g in times[times["facility_id"].isin(own)].groupby("facility_id"):
        for b in bands:
            gb = g[g["minutes"] <= b]
            if gb.empty:
                continue
            gin = gb[gb["in_state_cell"]]
            overlap = reach_counts[b].reindex(gin["cell"]).fillna(0).to_numpy()
            w = gin["pop"].to_numpy()
            rec = {
                "facility_id": hid, "name": names.get(hid), "band_min": b,
                "cells": len(gb), "area_km2": round(float(gb["area"].sum()), 1),
                "residents_in_state": int(gb["pop"].sum()),
                "mean_hospitals_reachable": round(float(overlap.mean()), 2) if len(overlap) else None,
                "mean_hospitals_reachable_popw": round(float((overlap * w).sum() / w.sum()), 2) if w.sum() else None,
            }
            stats.append(rec)
            feats.append({**rec, "geometry": cells_polygon(gb["cell"], cfg["simplify_deg"])})
        log.info("service areas: %s", names.get(hid, hid))

    gdf = gpd.GeoDataFrame(feats, crs="EPSG:4326")
    gdf.to_file(sdir / "service_areas.gpkg", layer="service_areas", driver="GPKG")
    pd.DataFrame(stats).to_csv(sdir / "hospital_band_stats.csv", index=False)

    # ---- access of the state's residents, by hospital group ----
    grid_meta = read_json(sdir / "grid_meta.json", {})
    total = grid_meta.get("state_population_2020") or int(cells["pop"].sum())
    hidx = hosp.set_index("facility_id")
    coverage, median_min = [], {}
    for gname, f in GROUPS.items():
        ids = set(hidx.index[f(hidx)])
        nearest = t_in[t_in["facility_id"].isin(ids)].groupby("cell")["minutes"].min()
        res = pop.reindex(nearest.index).fillna(0)
        for b in bands:
            n = int(res[nearest <= b].sum())
            coverage.append({"group": gname, "band_min": b, "residents": n, "pct": round(100 * n / total, 2)})
        # population-weighted median drive time to the nearest hospital of this group
        order = nearest.sort_values()
        cum = pop.reindex(order.index).fillna(0).cumsum()
        median_min[gname] = round(float(order[cum >= total / 2].iloc[0]), 1) if len(cum) and cum.iloc[-1] >= total / 2 else None
    cov = pd.DataFrame(coverage)
    cov.to_csv(sdir / "coverage_by_band.csv", index=False)

    write_json(sdir / "state_summary.json", {
        "state": info["name"], "usps": info["usps"], "version": cfg["version"],
        "hospitals_in_state": int(hosp["in_state"].sum()),
        "border_hospitals_used": int((~hosp["in_state"]).sum()),
        "border_hospitals_by_state": hosp.loc[~hosp["in_state"], "state"].value_counts().to_dict(),
        "hospitals_in_state_by_category": hosp.loc[hosp["in_state"], "category"].value_counts().to_dict(),
        "state_population_2020": total,
        "median_minutes_to_nearest": median_min,
        "coverage_by_band": cov.to_dict("records"),
        "design": {
            "include_border_hospitals": cfg.get("include_border_hospitals", False),
            "include_canada": cfg.get("include_canada", False),
            "note": ("Percentages use the full 2020 state population as denominator; residents without "
                     "road access count as not covered. 'any_hospital_in_state_only' shows what the "
                     "figures would be without hospitals in neighbouring states."),
        },
        "network": read_json(sdir / "network_meta.json", {}),
        "grid": grid_meta,
        "times": read_json(sdir / "times_status.json", {}),
    })
    log.info("outputs written for %s; median minutes to nearest: %s", info["name"], median_min)


if __name__ == "__main__":
    main()
