"""Routing-based checks (need the OSRM server from pipeline/osrm.sh running).

  1. engine validation : tract-to-tract drive times from our OSRM vs. OpenTimes (same origin and
                         destination points), on a sample stratified by travel time
  2. aggregation check : for a population-weighted sample of Census blocks, the time from the block's
                         own point and from a resolution-9 hexagon, vs. the resolution-8 hexagon we use
  3. closures          : hospitals that were open on the baseline date but have since closed (CMS
                         Provider of Services file) are geocoded and routed from every resident hexagon,
                         so access in the baseline year can be rebuilt

Usage: python -m analysis.route_checks --state michigan [--only engine,aggregation,closures]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor

import h3
import numpy as np
import pandas as pd

from pipeline.common import haversine_km, log, reach_km, settings, state_info
from pipeline.times import _route, osrm_table

from . import sources
from .common import acfg, blocks, group_ids, load_release, work_dir


# ---------------------------------------------------------------- 1. engine validation
def engine_validation(state: str):
    c, cfg = acfg(), settings()
    fips = state_info(state)["fips"]
    ot = sources.opentimes(fips)
    tc = sources.tract_centroids(fips).set_index("tract")
    ot = ot[ot["origin"].isin(tc.index) & ot["dest"].isin(tc.index) & (ot["origin"] != ot["dest"])
            & (ot["minutes"] <= cfg["max_minutes"])].copy()
    rng = np.random.default_rng(c["seed"])
    ot["bin"] = (ot["minutes"] // 10).clip(upper=11)
    per = max(1, c["validation_engine_pairs"] // 12)
    sample = pd.concat([g.sample(min(len(g), per), random_state=int(rng.integers(1e9)))
                        for _, g in ot.groupby("bin")], ignore_index=True)
    log.info("engine validation: %s tract pairs", len(sample))

    def one(origin, g):
        o = tc.loc[origin]
        dst = tc.loc[g["dest"]][["lat", "lon"]].to_numpy()
        res = []
        for j in range(0, len(dst), 100):
            mins, ss, ds = osrm_table(cfg["osrm_url"], np.array([[o["lat"], o["lon"]]]), dst[j:j + 100])
            for k, dest in enumerate(g["dest"].to_numpy()[j:j + 100]):
                res.append((origin, dest, float(mins[0, k]), float(ss[0]), float(ds[k])))
        return res

    rows = []
    with ThreadPoolExecutor(cfg["osrm_parallel_requests"]) as ex:
        for r in ex.map(lambda kv: one(*kv), sample.groupby("origin")):
            rows += r
    ours = pd.DataFrame(rows, columns=["origin", "dest", "our_minutes", "origin_snap_m", "dest_snap_m"])
    out = sample.merge(ours, on=["origin", "dest"]).rename(columns={"minutes": "opentimes_minutes"})
    out.drop(columns="bin", errors="ignore").to_parquet(work_dir(state) / "validation_engine.parquet", index=False)


# ---------------------------------------------------------------- 2. aggregation check
def aggregation_check(state: str):
    c, cfg = acfg(), settings()
    rel = load_release(state)
    b = blocks(state, rel)
    b = b[b["cell"].notna()].reset_index(drop=True)
    ids = group_ids(rel["hosp"], c["main_group"])
    t = rel["times"][rel["times"]["facility_id"].isin(ids)]
    t = t[t["cell"].isin(set(b["cell"]))].sort_values("minutes")
    top = t.groupby("cell").head(c["aggregation_hospitals_per_block"])
    by_cell = {cell: g for cell, g in top.groupby("cell")}
    hll = rel["hosp"].set_index("facility_id")[["lat", "lon"]]
    rng = np.random.default_rng(c["seed"])
    n = min(c["aggregation_blocks"], len(b))
    pick = rng.choice(len(b), size=n, replace=False, p=b["pop"] / b["pop"].sum())
    res9 = cfg["h3_resolution"] + 1

    def one(i):
        r = b.iloc[i]
        g = by_cell.get(r["cell"])
        if g is None:
            return None
        dst = hll.loc[g["facility_id"]].to_numpy()
        c9 = h3.cell_to_latlng(h3.latlng_to_cell(r["lat"], r["lon"], res9))
        mins, ss, _ = osrm_table(cfg["osrm_url"], np.array([[r["lat"], r["lon"]], list(c9)]), dst)
        return (r["geoid"], int(r["pop"]), bool(r["urban"]), float(g["minutes"].min()),
                float(np.nanmin(mins[0])), float(np.nanmin(mins[1])), float(ss[0]), float(ss[1]))

    with ThreadPoolExecutor(cfg["osrm_parallel_requests"]) as ex:
        rows = [r for r in ex.map(one, pick) if r is not None]
    out = pd.DataFrame(rows, columns=["geoid", "pop", "urban", "hex_minutes", "block_minutes", "res9_minutes",
                                      "block_snap_m", "res9_snap_m"])
    out.to_parquet(work_dir(state) / "aggregation_check.parquet", index=False)
    log.info("aggregation check: %s blocks", len(out))


# ---------------------------------------------------------------- 3. closures
def closed_hospitals(state: str, rel: dict) -> pd.DataFrame:
    """General acute / critical access hospitals open on the baseline date and terminated since."""
    from pipeline.hospitals import geocode_batch

    c, cfg = acfg(), settings()
    info = state_info(state)
    base = pd.Timestamp(c["baseline_date"])
    pos = sources.pos_hospitals()
    states = [info["usps"]] + list(info.get("neighbors", []))
    current = set(rel["hosp"]["facility_id"])
    cl = pos[(pos["subtype"].isin(["01", "11"])) & (~pos["active"]) & (pos["state"].isin(states))
             & (pos["term_date"] > base) & ((pos["start_date"] <= base) | pos["start_date"].isna())
             & (~pos["ccn"].isin(current))].copy()
    cl = cl.rename(columns={"ccn": "facility_id"})
    log.info("closures: %s candidate terminated hospitals", len(cl))
    if cl.empty:
        return cl
    geo = geocode_batch(cl[["facility_id", "address", "city", "state", "zip"]], cfg["census_geocoder_benchmark"])
    cl = cl.merge(geo[["facility_id", "lat", "lon", "geocode_status"]], on="facility_id", how="left")
    cl = apply_review_locations(cl, cfg)
    # a terminated record at the site of a current hospital = CCN change / merger, not a closure
    cur = rel["hosp"][["lat", "lon"]].to_numpy()
    d = np.array([haversine_km(la, lo, cur[:, 0], cur[:, 1]).min() * 1000 if pd.notna(la) else np.nan
                  for la, lo in zip(cl["lat"], cl["lon"])])
    cl["m_to_current_hospital"] = d.round()
    cl["same_site_as_current"] = d <= c["same_site_m"]
    # only those within reach of the state's residents
    st, _ = sources.boundaries()
    poly = st[st["STUSPS"] == info["usps"]].to_crs("EPSG:5070").union_all()
    import geopandas as gpd
    pts = gpd.GeoSeries(gpd.points_from_xy(cl["lon"], cl["lat"]), crs="EPSG:4326").to_crs("EPSG:5070")
    cl["km_to_state"] = (pts.distance(poly) / 1000).round(1).to_numpy()
    cl["in_reach"] = cl["km_to_state"] <= reach_km(cfg)
    cl["category"] = np.where(cl["subtype"] == "11", "critical_access", "general_acute")
    return cl


def load_review() -> pd.DataFrame:
    """config/closures_review.csv: a decision for each terminated hospital (see docs/ANALYSIS.md)."""
    from pipeline.common import CONFIG
    p = CONFIG / "closures_review.csv"
    if not p.exists():
        return pd.DataFrame(columns=["facility_id", "decision", "include"])
    return pd.read_csv(p, dtype={"facility_id": str, "address": str})


def apply_review_locations(cl: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Coordinates or an address from the review file for terminated hospitals whose CMS address
    did not geocode (or geocoded to the wrong place)."""
    from pipeline.hospitals import geocode_one
    rv = load_review()
    for r in rv.itertuples():
        m = cl["facility_id"] == r.facility_id
        if not m.any():
            continue
        if pd.notna(getattr(r, "lat", np.nan)) and pd.notna(getattr(r, "lon", np.nan)):
            cl.loc[m, ["lat", "lon"]] = [float(r.lat), float(r.lon)]
            cl.loc[m, "geocode_status"] = "Review_latlon"
        elif isinstance(getattr(r, "address", None), str) and r.address.strip():
            for a in r.address.split("|"):
                g = geocode_one(a.strip(), cl.loc[m, "state"].iloc[0], cfg["census_geocoder_benchmark"])
                if g:
                    cl.loc[m, ["lat", "lon"]] = [g[0], g[1]]
                    cl.loc[m, "geocode_status"] = "Review_address"
                    break
            else:
                log.warning("closures: review address for %s did not geocode", r.facility_id)
    return cl


def closures(state: str):
    cfg = settings()
    rel = load_release(state)
    cl = closed_hospitals(state, rel)
    w = work_dir(state)
    cl.to_csv(w / "closed_hospitals.csv", index=False)
    use = cl[cl["lat"].notna() & ~cl["same_site_as_current"] & cl["in_reach"]] if len(cl) else cl
    log.info("closures: routing %s closed hospitals", len(use))
    rows = []
    if len(use):
        cells = rel["cells"][rel["cells"]["in_state"]].copy()
        cells["group"] = [h3.cell_to_parent(x, 5) for x in cells["cell"]]
        hosp = use[["facility_id", "lat", "lon"]].reset_index(drop=True)

        def one(kv):
            gid, g = kv
            lat, lon = g["lat"].to_numpy(), g["lon"].to_numpy()
            clat, clon = lat.mean(), lon.mean()
            rad = haversine_km(lat, lon, clat, clon).max()
            cand = hosp[haversine_km(hosp["lat"].to_numpy(), hosp["lon"].to_numpy(), clat, clon) <= reach_km(cfg) + rad]
            out, so, hs = [], [], {}
            if len(cand):
                _route(cfg, g["cell"].to_numpy(), g[["lat", "lon"]].to_numpy(), cand["facility_id"].to_numpy(),
                       cand[["lat", "lon"]].to_numpy(), out, so, hs, False)
            return out

        with ThreadPoolExecutor(cfg["osrm_parallel_requests"]) as ex:
            for r in ex.map(one, cells.groupby("group")):
                rows += r
    ht = pd.DataFrame(rows, columns=["cell", "facility_id", "minutes"])
    ht["minutes"] = ht["minutes"].astype("float32")
    ht.to_parquet(w / "hist_times.parquet", index=False)
    log.info("closures: %s cell-hospital times", f"{len(ht):,}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="michigan")
    ap.add_argument("--only", default="engine,aggregation,closures")
    a = ap.parse_args()
    steps = {"engine": engine_validation, "aggregation": aggregation_check, "closures": closures}
    for s in a.only.split(","):
        try:
            steps[s](a.state)
        except Exception as e:  # noqa: BLE001  (one failed check must not stop the others)
            log.error("route check '%s' failed: %s", s, e, exc_info=True)
            (work_dir(a.state) / f"FAILED_{s}.txt").write_text(repr(e))


if __name__ == "__main__":
    main()
