"""Step 5: drive times from every grid cell to every reachable hospital in the state.

Direction: cell (patient) -> hospital, one-way, free-flow car travel (OSRM car profile).
Work is split into groups of nearby cells (H3 parent at res 5). Each finished group is
saved as its own small file, so a run that hits the GitHub time limit can resume the next
day where it stopped (the workflow caches work/<state>/times_chunks/).

Only pairs with time <= max_minutes are kept.
Cells whose centre is more than snap_max_m from a road (OSRM 'snap' distance) are dropped.

Usage:  python -m pipeline.times --state michigan [--deadline <unix time>]
"""
from __future__ import annotations

import argparse
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import h3
import numpy as np
import pandas as pd
import requests

from .common import destination_hospitals, haversine_km, log, reach_km, settings, state_dir, state_info, write_json

_local = threading.local()


def session() -> requests.Session:
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
    return _local.s


def osrm_table(base: str, src: np.ndarray, dst: np.ndarray):
    """src, dst: arrays of (lat, lon). Returns (minutes[src,dst], src_snap_m, dst_snap_m)."""
    pts = np.vstack([src, dst])
    coords = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in pts)
    ns = len(src)
    params = {
        "sources": ";".join(map(str, range(ns))),
        "destinations": ";".join(map(str, range(ns, len(pts)))),
        "annotations": "duration",
    }
    url = f"{base}/table/v1/driving/{coords}"
    for attempt in range(1, 6):
        try:
            r = session().get(url, params=params, timeout=600)
            j = r.json()
            if j.get("code") != "Ok":
                raise RuntimeError(j.get("code"), j.get("message"))
            dur = np.array([[np.nan if v is None else v for v in row] for row in j["durations"]], float)
            ssnap = np.array([w.get("distance", 0.0) for w in j["sources"]], float)
            dsnap = np.array([w.get("distance", 0.0) for w in j["destinations"]], float)
            return dur / 60.0, ssnap, dsnap
        except Exception as e:  # noqa: BLE001
            log.warning("OSRM request failed (%s/5): %s", attempt, e)
            time.sleep(5 * attempt)
    raise RuntimeError("OSRM table failed repeatedly")


def _route(cfg, src_cells, src_ll, dst_ids, dst_ll, rows, snapped_out, hsnap, record_snap):
    bs, bd = cfg["batch_sources"], cfg["batch_destinations"]
    for i in range(0, len(src_ll), bs):
        src = src_ll[i:i + bs]
        sc = src_cells[i:i + bs]
        for j in range(0, len(dst_ll), bd):
            mins, ssnap, dsnap = osrm_table(cfg["osrm_url"], src, dst_ll[j:j + bd])
            for k, hid in enumerate(dst_ids[j:j + bd]):
                hsnap[hid] = float(dsnap[k])
            ok_src = ssnap <= cfg["snap_max_m"]
            if j == 0 and record_snap:
                snapped_out += [(c, float(x)) for c, x, ok in zip(sc, ssnap, ok_src) if not ok]
            si, hj = np.nonzero((mins <= cfg["max_minutes"]) & ok_src[:, None])
            for a, b in zip(si, hj):
                rows.append((sc[a], dst_ids[j + b], round(float(mins[a, b]), 1)))


def run_group(gid, cells: pd.DataFrame, hosp: pd.DataFrame, cfg: dict, out_dir):
    """Route one group of nearby cells.
    - every cell -> in-state hospitals within reach (full service areas)
    - in-state cells only -> border hospitals within reach (complete access for residents)"""
    lat, lon = cells["lat"].to_numpy(), cells["lon"].to_numpy()
    clat, clon = lat.mean(), lon.mean()
    radius = haversine_km(lat, lon, clat, clon).max()
    d = haversine_km(hosp["lat"].to_numpy(), hosp["lon"].to_numpy(), clat, clon)
    cand = hosp[d <= reach_km(cfg) + radius]
    rows, snapped_out, hsnap = [], [], {}
    own = cand[cand["in_state"]]
    border = cand[~cand["in_state"]]
    if not own.empty:
        _route(cfg, cells["cell"].to_numpy(), cells[["lat", "lon"]].to_numpy(),
               own["facility_id"].to_numpy(), own[["lat", "lon"]].to_numpy(), rows, snapped_out, hsnap, True)
    res_cells = cells[cells["in_state"]] if "in_state" in cells else cells
    if not border.empty and not res_cells.empty:
        _route(cfg, res_cells["cell"].to_numpy(), res_cells[["lat", "lon"]].to_numpy(),
               border["facility_id"].to_numpy(), border[["lat", "lon"]].to_numpy(), rows, snapped_out, hsnap,
               own.empty)
    df = pd.DataFrame(rows, columns=["cell", "facility_id", "minutes"])
    df["minutes"] = df["minutes"].astype("float32")
    df.to_parquet(out_dir / f"{gid}.parquet", index=False)
    pd.DataFrame(snapped_out, columns=["cell", "snap_m"]).drop_duplicates("cell") \
        .to_parquet(out_dir / f"{gid}.snapout.parquet", index=False)
    return gid, len(df), hsnap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--deadline", type=float, default=None, help="unix time to stop starting new groups")
    args = ap.parse_args()
    cfg = settings()
    info = state_info(args.state)
    sdir = state_dir(args.state)
    chunks = sdir / "times_chunks"
    chunks.mkdir(exist_ok=True)

    cells = pd.read_parquet(sdir / "cells.parquet")
    hosp = destination_hospitals(args.state, cfg)
    log.info("destinations: %s hospitals in %s, %s border hospitals in other states",
             int(hosp["in_state"].sum()), info["usps"], int((~hosp["in_state"]).sum()))
    cells["group"] = [h3.cell_to_parent(c, 5) for c in cells["cell"]]
    groups = sorted(cells["group"].unique())
    done = {p.stem for p in chunks.glob("*.parquet") if not p.stem.endswith(".snapout")}
    todo = [g for g in groups if g not in done]
    log.info("%s groups total, %s already done, %s to do", len(groups), len(done), len(todo))

    hsnap_path = sdir / "hospital_snap.json"
    from .common import read_json
    hsnap = read_json(hsnap_path, {})
    t0, finished = time.time(), 0
    by_group = dict(tuple(cells.groupby("group")))
    with ThreadPoolExecutor(cfg["osrm_parallel_requests"]) as ex:
        futs = {}
        it = iter(todo)

        def submit_next():
            if args.deadline and time.time() > args.deadline:
                return False
            g = next(it, None)
            if g is None:
                return False
            futs[ex.submit(run_group, g, by_group[g], hosp, cfg, chunks)] = g
            return True

        for _ in range(cfg["osrm_parallel_requests"] * 2):
            submit_next()
        while futs:
            for f in as_completed(list(futs)):
                futs.pop(f)
                _, n, hs = f.result()
                hsnap.update(hs)
                finished += 1
                if finished % 50 == 0 or finished == len(todo):
                    rate = finished / (time.time() - t0)
                    log.info("groups %s/%s (%.2f/s, ~%.0f min left)", finished, len(todo), rate,
                             (len(todo) - finished) / max(rate, 1e-9) / 60)
                submit_next()
                break
    write_json(hsnap_path, hsnap)

    done = {p.stem for p in chunks.glob("*.parquet") if not p.stem.endswith(".snapout")}
    complete = all(g in done for g in groups)
    status = {"groups_total": len(groups), "groups_done": len(done), "complete": complete}
    if complete:
        parts = [pd.read_parquet(p) for p in sorted(chunks.glob("*.parquet")) if not p.stem.endswith(".snapout")]
        times = pd.concat(parts, ignore_index=True).sort_values(["cell", "minutes"])
        times.to_parquet(sdir / "times.parquet", index=False)
        so = [pd.read_parquet(p) for p in sorted(chunks.glob("*.snapout.parquet"))]
        pd.concat(so, ignore_index=True).to_parquet(sdir / "cells_not_snapped.parquet", index=False)
        status.update(pairs=len(times), cells_with_time=int(times["cell"].nunique()))
        log.info("times complete: %s cell-hospital pairs", f"{len(times):,}")
    else:
        log.info("stopped at the time limit: %s/%s groups done; the next run will resume", len(done), len(groups))
    write_json(sdir / "times_status.json", status)


if __name__ == "__main__":
    main()
