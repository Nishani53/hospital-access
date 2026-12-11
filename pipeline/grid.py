"""Step 4: the grid of places people travel FROM.

Grid = H3 hexagons (settings: h3_resolution, default 8 = ~0.74 km2).
A hexagon is kept if
  (a) a drivable OSM road passes through it (so its centre can snap to a road), and
  (b) it lies within the straight-line reach (max_minutes x max_speed) of at least one
      hospital in this state.
Water, roadless forest and far-away places are dropped, which saves most of the routing time.

Each hexagon also gets the 2020 Census population of the state's blocks whose internal
point falls inside it (block population is in the TIGER/Line TABBLOCK20 files).

Usage:  python -m pipeline.grid --state michigan
"""
from __future__ import annotations

import argparse

import geopandas as gpd
import h3
import numpy as np
import osmium
import pandas as pd

from .common import WORK, download, haversine_km, load_hospitals, log, reach_km, settings, state_dir, state_info, write_json

DRIVABLE = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
    "residential", "living_street", "service", "road",
}


class RoadCells(osmium.SimpleHandler):
    """Collect rounded coordinates of every node on a drivable road."""

    def __init__(self):
        super().__init__()
        self.keys: set[tuple[int, int]] = set()

    def way(self, w):
        if w.tags.get("highway") not in DRIVABLE:
            return
        prev = None
        for n in w.nodes:
            loc = n.location
            if not loc.valid():
                prev = None
                continue
            lat, lon = loc.lat, loc.lon
            if prev is not None:
                # Long straight segments (rural section-line roads) can have nodes 1-2 km apart;
                # add points every ~0.002 deg (~200 m) so every hexagon the road crosses is found.
                plat, plon = prev
                steps = int(max(abs(lat - plat), abs(lon - plon)) / 0.002)
                for k in range(1, steps + 1):
                    f = k / (steps + 1)
                    self.keys.add((round((plat + f * (lat - plat)) * 1000), round((plon + f * (lon - plon)) * 1000)))
            # round to ~0.001 deg (~100 m) before indexing: same cells, far fewer H3 calls
            self.keys.add((round(lat * 1000), round(lon * 1000)))
            prev = (lat, lon)


def road_cells(pbf, res: int) -> set[str]:
    h = RoadCells()
    h.apply_file(str(pbf), locations=True)
    log.info("%s distinct road points (rounded)", f"{len(h.keys):,}")
    return {h3.latlng_to_cell(a / 1000, b / 1000, res) for a, b in h.keys}


def within_reach(cells: list[str], hosp: pd.DataFrame, km: float) -> np.ndarray:
    lat = np.array([h3.cell_to_latlng(c)[0] for c in cells])
    lon = np.array([h3.cell_to_latlng(c)[1] for c in cells])
    keep = np.zeros(len(cells), bool)
    for hl, ho in zip(hosp["lat"].to_numpy(), hosp["lon"].to_numpy()):
        keep |= haversine_km(lat, lon, hl, ho) <= km
    return keep


def block_population(cfg, fips: str, res: int) -> pd.DataFrame:
    z = download(cfg["census_blocks_url"].format(fips=fips), WORK / "cache" / f"tabblock20_{fips}.zip")
    b = gpd.read_file(f"zip://{z}", columns=["INTPTLAT20", "INTPTLON20", "POP20"], ignore_geometry=True)
    b = b[b["POP20"].astype(int) > 0]
    cells = [h3.latlng_to_cell(float(a), float(o), res) for a, o in zip(b["INTPTLAT20"], b["INTPTLON20"])]
    pop = pd.DataFrame({"cell": cells, "pop": b["POP20"].astype(int).to_numpy()})
    return pop.groupby("cell", as_index=False)["pop"].sum()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--pbf", help="override road file (used by tests)")
    args = ap.parse_args()
    cfg = settings()
    info = state_info(args.state)
    sdir = state_dir(args.state)
    res = cfg["h3_resolution"]
    out = sdir / "cells.parquet"
    if out.exists():
        log.info("grid already built: %s", out)
        return

    hosp = load_hospitals(info["usps"])
    log.info("%s geocoded hospitals in %s", len(hosp), info["usps"])
    pbf = args.pbf or (sdir / "osrm" / "region.osm.pbf")
    cells = sorted(road_cells(pbf, res))
    log.info("%s road cells in the network area", f"{len(cells):,}")
    keep = within_reach(cells, hosp, reach_km(cfg))
    cells = [c for c, k in zip(cells, keep) if k]
    log.info("%s road cells within %.0f km of a %s hospital", f"{len(cells):,}", reach_km(cfg), info["usps"])

    df = pd.DataFrame({"cell": cells})
    ll = np.array([h3.cell_to_latlng(c) for c in cells])
    df["lat"], df["lon"] = ll[:, 0], ll[:, 1]

    pop = block_population(cfg, info["fips"], res)
    state_pop = int(pop["pop"].sum())
    road = set(cells)
    on_grid = pop[pop["cell"].isin(road)]
    off_grid = pop[~pop["cell"].isin(road)]
    moved, unplaced = reassign_to_nearest_road_cell(off_grid, road, max_rings=cfg.get("pop_max_rings", 6))
    allpop = pd.concat([on_grid, moved[["cell", "pop"]]]).groupby("cell", as_index=False)["pop"].sum()
    df = df.merge(allpop, on="cell", how="left")
    df["pop"] = df["pop"].fillna(0).astype(int)

    # in_state: hexagon centre inside the state (1 km tolerance for shorelines) or has residents
    st = gpd.read_file(sdir / "state.geojson").to_crs("EPSG:5070").buffer(1000).to_crs("EPSG:4326").union_all()
    inside = gpd.GeoSeries(gpd.points_from_xy(df["lon"], df["lat"]), crs="EPSG:4326").within(st).to_numpy()
    df["in_state"] = inside | (df["pop"] > 0)

    df.to_parquet(out, index=False)
    moved.to_parquet(sdir / "pop_moved_to_road_cell.parquet", index=False)
    unplaced.to_parquet(sdir / "pop_without_road_access.parquet", index=False)
    w = moved["pop"].to_numpy()
    write_json(sdir / "grid_meta.json", {
        "h3_resolution": res,
        "cells": len(df),
        "cells_in_state": int(df["in_state"].sum()),
        "state_population_2020": state_pop,
        "population_in_road_cells": int(on_grid["pop"].sum()),
        "population_moved_to_nearest_road_cell": int(w.sum()),
        "moved_distance_km_mean_popweighted": round(float((moved["moved_km"] * w).sum() / w.sum()), 2) if w.sum() else 0,
        "moved_distance_km_max": round(float(moved["moved_km"].max()), 2) if len(moved) else 0,
        "population_without_road_access": int(unplaced["pop"].sum()),
        "note": ("Residents whose hexagon has no drivable road were moved to the nearest hexagon with one "
                 "(within pop_max_rings rings, ~0.9 km per ring). Residents farther away "
                 "(e.g. islands without a car ferry) are reported as without road access."),
    })
    log.info("grid: %s cells; residents: %s in road cells, %s moved to the nearest road cell, %s without road access",
             f"{len(df):,}", f"{int(on_grid['pop'].sum()):,}", f"{int(w.sum()):,}", f"{int(unplaced['pop'].sum()):,}")


def reassign_to_nearest_road_cell(off: pd.DataFrame, road: set, max_rings: int = 6):
    """Move population from hexagons without a road to the nearest hexagon that has one."""
    rows, left = [], []
    for c, p in zip(off["cell"], off["pop"]):
        lat0, lon0 = h3.cell_to_latlng(c)
        best = None
        for k in range(1, max_rings + 1):
            cand = [x for x in h3.grid_ring(c, k) if x in road]
            if cand:
                d = [float(haversine_km(lat0, lon0, *h3.cell_to_latlng(x))) for x in cand]
                m = int(np.argmin(d))
                best = (cand[m], d[m])
                break
        if best:
            rows.append((c, best[0], int(p), round(best[1], 3)))
        else:
            left.append((c, int(p)))
    moved = pd.DataFrame(rows, columns=["from_cell", "cell", "pop", "moved_km"])
    unplaced = pd.DataFrame(left, columns=["cell", "pop"])
    return moved, unplaced


if __name__ == "__main__":
    main()
