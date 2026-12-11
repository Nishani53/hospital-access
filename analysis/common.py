"""Shared helpers for the manuscript analyses.

Inputs : the state's published pipeline outputs in work/releases/<state>/ (GitHub release assets)
Work   : work/analysis/<state>/  (downloads, intermediate files)
Results: results/<state>/tables/*.csv and results/<state>/figures/*.png
"""
from __future__ import annotations

import os
from pathlib import Path

import h3
import numpy as np
import pandas as pd
import yaml

from pipeline.common import CONFIG, ROOT, WORK, hospital_category, is_er, log, settings, state_info  # noqa: F401

INF = 999.0          # "no hospital of this group within 120 min" (or no road access)


def acfg() -> dict:
    with open(CONFIG / "analysis.yml") as f:
        return yaml.safe_load(f)


def release_dir(state: str) -> Path:
    return Path(os.environ.get("HA_RELEASES", WORK / "releases")) / state


def work_dir(state: str) -> Path:
    d = WORK / "analysis" / state
    (d / "cache").mkdir(parents=True, exist_ok=True)
    return d


def results_dir(state: str) -> Path:
    d = Path(os.environ.get("HA_RESULTS", ROOT / "results")) / state
    (d / "tables").mkdir(parents=True, exist_ok=True)
    (d / "figures").mkdir(parents=True, exist_ok=True)
    return d


def save_table(state: str, name: str, df: pd.DataFrame, index=False):
    p = results_dir(state) / "tables" / f"{name}.csv"
    df.to_csv(p, index=index)
    log.info("table  %s (%s rows)", p.name, len(df))
    return p


# ---------------------------------------------------------------- release data
def load_release(state: str) -> dict:
    d = release_dir(state)
    out = {
        "times": pd.read_parquet(d / "times.parquet"),
        "cells": pd.read_parquet(d / "cells.parquet"),
        "hosp": pd.read_csv(d / f"hospitals_{state}.csv", dtype={"facility_id": str, "zip": str}),
    }
    h = out["hosp"]
    if "in_state" not in h:
        h["in_state"] = h["state"] == state_info(state)["usps"]
    h["in_state"] = h["in_state"].astype(str).str.lower().isin(["true", "1"])
    h["category"] = h["hospital_type"].map(hospital_category)
    h["er"] = h["emergency_services"].map(is_er)
    c = out["cells"]
    if "in_state" not in c:
        c["in_state"] = c["pop"] > 0
    for name in ("pop_moved_to_road_cell", "pop_without_road_access"):
        p = d / f"{name}.parquet"
        out[name] = pd.read_parquet(p) if p.exists() else None
    return out


GROUP_RULES = {
    "any_hospital": lambda h: pd.Series(True, index=h.index),
    "general_acute_incl_cah": lambda h: h["category"].isin(["general_acute", "critical_access"]),
    "general_acute_with_er": lambda h: h["category"].isin(["general_acute", "critical_access"]) & h["er"],
    "critical_access": lambda h: h["category"] == "critical_access",
    "any_hospital_in_state_only": lambda h: h["in_state"],
}
GROUP_LABELS = {
    "any_hospital": "Any hospital",
    "general_acute_incl_cah": "General acute (incl. critical access)",
    "general_acute_with_er": "General acute with emergency department",
    "critical_access": "Critical access hospitals",
    "any_hospital_in_state_only": "Any hospital, in-state only",
}


def group_ids(hosp: pd.DataFrame, group: str) -> set:
    return set(hosp.loc[GROUP_RULES[group](hosp), "facility_id"])


def nearest_by_cell(times: pd.DataFrame, ids: set, cells=None) -> pd.Series:
    t = times[times["facility_id"].isin(ids)]
    if cells is not None:
        t = t[t["cell"].isin(cells)]
    return t.groupby("cell")["minutes"].min()


def count_within(times: pd.DataFrame, ids: set, band: float, cells=None) -> pd.Series:
    t = times[times["facility_id"].isin(ids) & (times["minutes"] <= band)]
    if cells is not None:
        t = t[t["cell"].isin(cells)]
    return t.groupby("cell").size()


# ---------------------------------------------------------------- blocks (the residents)
def blocks(state: str, rel: dict) -> pd.DataFrame:
    """2020 Census blocks with residents, each linked to the hexagon it is routed from.

    columns: geoid, tract, county, pop, lat, lon, hex, cell (routed hexagon or None), urban
    """
    from . import sources

    w = work_dir(state)
    p = w / "blocks.parquet"
    if p.exists():
        return pd.read_parquet(p)
    cfg = settings()
    info = state_info(state)
    b = sources.census_blocks(info["fips"])
    b["hex"] = [h3.latlng_to_cell(a, o, cfg["h3_resolution"]) for a, o in zip(b["lat"], b["lon"])]
    road = set(rel["cells"]["cell"])
    moved = rel.get("pop_moved_to_road_cell")
    mmap = dict(zip(moved["from_cell"], moved["cell"])) if moved is not None and len(moved) else {}
    b["cell"] = [h if h in road else mmap.get(h) for h in b["hex"]]
    b["urban"] = sources.urban_flags(b["lat"].to_numpy(), b["lon"].to_numpy())
    b.to_parquet(p, index=False)
    log.info("blocks: %s with residents; %s urban; %s without road access",
             f"{len(b):,}", f"{int(b['urban'].sum()):,}", f"{int(b['cell'].isna().sum()):,}")
    return b


def block_minutes(b: pd.DataFrame, nearest: pd.Series) -> np.ndarray:
    """Minutes from each block to the nearest hospital of a group (INF if none within 120 min)."""
    return b["cell"].map(nearest).fillna(INF).to_numpy(dtype=float)


def weighted_quantile(x: np.ndarray, w: np.ndarray, q: float) -> float:
    o = np.argsort(x)
    cw = np.cumsum(w[o])
    if cw[-1] == 0:
        return float("nan")
    return float(x[o][np.searchsorted(cw, q * cw[-1])])


def haversine_m(lat1, lon1, lat2, lon2):
    from pipeline.common import haversine_km
    return haversine_km(lat1, lon1, lat2, lon2) * 1000.0
