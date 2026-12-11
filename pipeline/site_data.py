"""Step 7: build the website (static files for GitHub Pages).

Combines every finished state and writes _site/:
  index.html, about.html, assets/      copied from web/
  data/status.json                     versions, dates, per-state summaries
  data/hospitals.json                  processed hospitals (index i is used by lookup files)
  data/areas/<facility_id>.json        service-area polygons per band for one hospital
  data/lookup/<h3 res-4 parent>.json   for each grid cell: hospitals reachable and minutes
  data/access.geojson                  overview: drive time to the nearest hospital (res-6 hexagons)

Completeness: hospitals in states that are NOT processed yet are not in the lookup.
For each cell we store `complete_to`: the travel time up to which the list is guaranteed
complete. It is the straight-line distance to the nearest unprocessed hospital divided by
the maximum speed (a lower bound on the drive time). Example: a cell 40 km from an
unprocessed Ohio hospital gets complete_to = 40 / 130 km/h = 18 min.

Usage:
  python -m pipeline.site_data --from-work            (use work/<state>/ outputs; local runs and tests)
  python -m pipeline.site_data --releases work/releases (use downloaded GitHub release assets)
"""
from __future__ import annotations

import argparse
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import h3
import numpy as np
import pandas as pd

from .common import PROGRESS, ROOT, WORK, haversine_km, hospital_category, load_hospitals, log, read_json, settings, states_config, write_json

SITE = Path(__import__("os").environ.get("HA_SITE", ROOT / "_site"))


HOLE_MAX_DEG2 = 4e-4   # ~3-4 km2 at US latitudes (about 5 res-8 hexagons)


def fill_small_holes(geom):
    """Remove interior rings smaller than HOLE_MAX_DEG2; keep real gaps such as lakes."""
    from shapely.geometry import MultiPolygon, Polygon

    def fix(p):
        return Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area > HOLE_MAX_DEG2])
    if geom is None or geom.is_empty:
        return geom
    if geom.geom_type == "Polygon":
        return fix(geom)
    if geom.geom_type == "MultiPolygon":
        return MultiPolygon([fix(p) for p in geom.geoms])
    return geom


def state_sources(args) -> dict[str, Path]:
    status = read_json(PROGRESS, {"states": {}})["states"]
    done = [s for s, v in status.items() if v.get("status") == "done"]
    if args.releases:
        # Use every state that has published outputs, even while it is being re-run
        # (its status is then "partial" or "failed", but the last release is still valid).
        done = [s["id"] for s in states_config()["queue"]]
    if args.only:
        done = [s for s in args.only.split(",")]
    base = Path(args.releases) if args.releases else WORK
    out = {}
    for s in done:
        d = base / s
        if (d / "times.parquet").exists():
            out[s] = d
        else:
            log.warning("no outputs found for %s in %s", s, d)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-work", action="store_true")
    ap.add_argument("--releases", default=None)
    ap.add_argument("--only", default=None, help="comma-separated state ids (tests)")
    args = ap.parse_args()
    cfg = settings()
    queue = {s["id"]: s for s in states_config()["queue"]}

    if SITE.exists():
        shutil.rmtree(SITE)
    shutil.copytree(ROOT / "web", SITE)
    data = SITE / "data"
    (data / "areas").mkdir(parents=True)
    (data / "lookup").mkdir(parents=True)

    sources = state_sources(args)
    status = read_json(PROGRESS, {"states": {}})
    states_out = []
    for sid, s in queue.items():
        st = status["states"].get(sid, {})
        rec = {"id": sid, "name": s["name"], "usps": s["usps"], "status": st.get("status", "pending"),
               "finished_at": st.get("finished_at")}
        if sid in sources:
            rec["summary"] = read_json(sources[sid] / "state_summary.json", {})
            if rec["status"] != "done":          # published results exist; a re-run is in progress
                rec["pipeline_status"] = rec["status"]
                rec["status"] = "done"
        states_out.append(rec)

    # ---------- hospitals ----------
    usps_done = [queue[s]["usps"] for s in sources]
    all_h = load_hospitals()
    frames = []
    for sid, d in sources.items():
        f = d / f"hospitals_{sid}.csv"
        frames.append(pd.read_csv(f, dtype={"facility_id": str, "zip": str}) if f.exists()
                      else load_hospitals(queue[sid]["usps"]))
    hosp = pd.concat(frames, ignore_index=True) if frames else all_h.iloc[0:0]
    hosp = hosp.drop_duplicates("facility_id").reset_index(drop=True)
    if "in_state" not in hosp:
        hosp["in_state"] = hosp["state"].isin(usps_done)
    hosp["in_state"] = hosp["in_state"].astype(str).str.lower().isin(["true", "1"])
    hosp["category"] = hosp["hospital_type"].map(hospital_category)
    hosp["i"] = np.arange(len(hosp))
    idx = dict(zip(hosp["facility_id"], hosp["i"]))

    def clean(v):
        return None if pd.isna(v) else v

    write_json(data / "hospitals.json", [{
        "i": int(r.i), "id": r.facility_id, "name": clean(r.name), "address": clean(r.address),
        "city": clean(r.city), "state": clean(r.state), "zip": clean(r.zip), "phone": clean(r.phone),
        "type": clean(r.hospital_type), "ownership": clean(r.ownership),
        "er": str(r.emergency_services).strip().lower() in ("yes", "true", "y"),
        "rating": clean(getattr(r, "overall_rating", None)),
        "lat": round(float(r.lat), 6), "lon": round(float(r.lon), 6),
        "snap_m": None if pd.isna(getattr(r, "snap_m", np.nan)) else round(float(r.snap_m)),
        "category": r.category,
        # border hospital: in a neighbouring state, used as a destination for residents only
        "border": not bool(r.in_state),
    } for r in hosp.itertuples()], indent=None)

    # ---------- service areas ----------
    for sid, d in sources.items():
        gpkg = d / "service_areas.gpkg"
        if not gpkg.exists():
            continue
        g = gpd.read_file(gpkg)
        for hid, gg in g.groupby("facility_id"):
            gg = gg.sort_values("band_min", ascending=False).drop(columns=["name"]).copy()
            # fill pinholes: single hexagons with no road (or > 1 km from one) inside an area
            gg["geometry"] = gg.geometry.apply(fill_small_holes)
            gg["geometry"] = gg.geometry.set_precision(1e-5)  # ~1 m; keeps files small
            (data / "areas" / f"{hid}.json").write_text(gg.to_json(drop_id=True))

    # ---------- lookup + completeness ----------
    times = pd.concat([pd.read_parquet(d / "times.parquet") for d in sources.values()], ignore_index=True) \
        if sources else pd.DataFrame(columns=["cell", "facility_id", "minutes"])
    times = times[times["facility_id"].isin(idx)]
    times["h"] = times["facility_id"].map(idx).astype(int)
    cells = times["cell"].unique()

    # Residents' hexagons (inside a processed state) were routed to border hospitals too;
    # other hexagons only to the processed states' own hospitals.
    res_cells = set()
    for d in sources.values():
        cp = d / "cells.parquet"
        if cp.exists():
            cdf = pd.read_parquet(cp)
            sel = cdf["in_state"] if "in_state" in cdf else cdf["pop"] > 0
            res_cells |= set(cdf.loc[sel, "cell"])
    dest_ids = set(hosp["facility_id"])
    own_ids = set(hosp.loc[hosp["in_state"], "facility_id"])
    speed = cfg["max_speed_kmh"]
    p6 = pd.Series([h3.cell_to_parent(c, 6) for c in cells], index=cells)
    u6 = p6.unique()
    ll = np.array([h3.cell_to_latlng(p) for p in u6]) if len(u6) else np.zeros((0, 2))

    def bound_minutes(missing: pd.DataFrame) -> dict:
        """complete_to per res-6 parent, from the nearest hospital NOT routed for that hexagon."""
        if missing.empty or not len(u6):
            return {p: cfg["max_minutes"] for p in u6}
        best = np.full(len(u6), np.inf)
        ulat, ulon = missing["lat"].to_numpy(), missing["lon"].to_numpy()
        for k in range(0, len(ulat), 200):
            dd = haversine_km(ll[:, :1], ll[:, 1:], ulat[None, k:k + 200], ulon[None, k:k + 200])
            best = np.minimum(best, dd.min(axis=1))
        bound = np.clip((best - 6.0) / speed * 60.0, 0, cfg["max_minutes"])  # 6 km = res-6 parent margin
        return dict(zip(u6, np.floor(bound).astype(int)))

    b_res = bound_minutes(all_h[~all_h["facility_id"].isin(dest_ids)])
    b_other = bound_minutes(all_h[~all_h["facility_id"].isin(own_ids)])
    complete_to = {c: (b_res if c in res_cells else b_other)[p6[c]] for c in cells}

    shards: dict[str, dict] = defaultdict(dict)
    res_lookup = cfg["lookup_parent_res"]
    times = times.sort_values(["cell", "minutes"])
    for cell, g in times.groupby("cell", sort=False):
        flat = [int(complete_to[cell])]
        for h_, m in zip(g["h"].to_numpy(), g["minutes"].to_numpy()):
            flat += [int(h_), round(float(m), 1)]
        shards[h3.cell_to_parent(cell, res_lookup)][cell] = flat
    for p, d in shards.items():
        write_json(data / "lookup" / f"{p}.json", d, indent=None)
    log.info("lookup: %s cells in %s files", f"{len(cells):,}", len(shards))

    # ---------- overview layer ----------
    feats = []
    if len(times):
        er = set(hosp.loc[hosp["emergency_services"].astype(str).str.lower().isin(["yes", "true", "y"]), "facility_id"])
        nearest = times.groupby("cell")["minutes"].min()
        nearest_er = times[times["facility_id"].isin(er)].groupby("cell")["minutes"].min()
        df = pd.DataFrame({"t": nearest, "ter": nearest_er})
        df["p"] = [h3.cell_to_parent(c, cfg["access_layer_res"]) for c in df.index]
        df["cu"] = [complete_to[c] for c in df.index]
        agg = df.groupby("p").agg(t=("t", "median"), ter=("ter", "median"), cu=("cu", "min"))
        for p, r in agg.iterrows():
            ring = [[round(lon, 5), round(lat, 5)] for lat, lon in h3.cell_to_boundary(p)]
            ring.append(ring[0])
            feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]},
                          "properties": {"t": round(float(r.t), 1),
                                         "ter": None if pd.isna(r.ter) else round(float(r.ter), 1),
                                         "cu": int(r.cu)}})
    write_json(data / "access.geojson", {"type": "FeatureCollection", "features": feats}, indent=None)

    # ---------- overlap layer: how many hospitals are reachable within each band ----------
    # Counted per res-8 hexagon, then summarised (median) on res-7 hexagons (~5 km2) so the
    # whole state can be drawn at once. Same idea as overlapping procurement zones in
    # Khanal et al. (2026): more overlap = more choice / competition.
    ores = cfg.get("overlap_layer_res", 7)
    bands = cfg["bands_min"]
    ov = {"res": ores, "bands": bands, "cells": [], "all": [], "er": [], "cu": []}
    if len(times):
        er_mask = times["facility_id"].isin(er)
        base = pd.DataFrame(index=pd.Index(times["cell"].unique(), name="cell"))
        for b in bands:
            within = times["minutes"] <= b
            base[f"a{b}"] = times[within].groupby("cell").size()
            base[f"e{b}"] = times[within & er_mask].groupby("cell").size()
        base = base.fillna(0)
        base["p"] = [h3.cell_to_parent(c, ores) for c in base.index]
        base["cu"] = [complete_to[c] for c in base.index]
        agg = base.groupby("p").median().round().astype(int)
        agg["cu"] = base.groupby("p")["cu"].min()
        ov["cells"] = list(agg.index)
        ov["all"] = agg[[f"a{b}" for b in bands]].to_numpy().tolist()
        ov["er"] = agg[[f"e{b}" for b in bands]].to_numpy().tolist()
        ov["cu"] = agg["cu"].astype(int).tolist()
    write_json(data / "overlap.json", ov, indent=None)
    log.info("overlap layer: %s res-%s hexagons", len(ov["cells"]), ores)

    write_json(data / "status.json", {
        "version": cfg["version"],
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "bands_min": cfg["bands_min"],
        "max_minutes": cfg["max_minutes"],
        "max_speed_kmh": speed,
        "h3_resolution": cfg["h3_resolution"],
        "lookup_parent_res": res_lookup,
        "states": states_out,
        "hospitals_processed": len(hosp),
        "hospital_list": read_json(ROOT / "data" / "hospitals" / "hospitals_us.meta.json", {}),
    })
    size = sum(f.stat().st_size for f in SITE.rglob("*") if f.is_file()) / 1e6
    log.info("site built in %s (%.1f MB)", SITE, size)


if __name__ == "__main__":
    main()
