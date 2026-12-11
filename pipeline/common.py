"""Shared paths, settings and small helpers."""
from __future__ import annotations

import json
import logging
import math
import os
import time
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
WORK = Path(os.environ.get("HA_WORK", ROOT / "work"))
PROGRESS = Path(os.environ.get("HA_PROGRESS", ROOT / "progress" / "status.json"))
HOSPITALS_CSV = Path(os.environ.get("HA_HOSPITALS", DATA / "hospitals" / "hospitals_us.csv"))

EARTH_R_KM = 6371.0088

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hospital-access")


def settings() -> dict:
    with open(CONFIG / "settings.yml") as f:
        return yaml.safe_load(f)


def states_config() -> dict:
    with open(CONFIG / "states.yml") as f:
        return yaml.safe_load(f)


def state_info(state_id: str) -> dict:
    for s in states_config()["queue"]:
        if s["id"] == state_id:
            return s
    raise SystemExit(f"State '{state_id}' is not in config/states.yml")


def state_dir(state_id: str) -> Path:
    d = WORK / state_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def reach_km(cfg: dict) -> float:
    """Largest straight-line distance that can be driven within max_minutes."""
    return cfg["max_minutes"] / 60.0 * cfg["max_speed_kmh"]


def haversine_km(lat1, lon1, lat2, lon2):
    """Vectorised great-circle distance in km (numpy broadcasting)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_KM * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def read_json(path: Path, default=None):
    if not Path(path).exists():
        return default
    with open(path) as f:
        return json.load(f)


def write_json(path: Path, obj, indent=2):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, indent=indent, default=_json_default)


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if math.isnan(o) else float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, Path):
        return str(o)
    raise TypeError(type(o))


def download(url: str, dest: Path, retries: int = 4, chunk: int = 1 << 20) -> Path:
    """Stream a URL to disk with retries. Skips if the file already exists."""
    import requests

    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 0:
        log.info("cached: %s", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            log.info("downloading %s", url)
            with requests.get(url, stream=True, timeout=120,
                              headers={"User-Agent": "hospital-access research pipeline"}) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for part in r.iter_content(chunk):
                        f.write(part)
            tmp.rename(dest)
            return dest
        except Exception as e:  # noqa: BLE001
            log.warning("download failed (%s/%s): %s", attempt, retries, e)
            time.sleep(10 * attempt)
    raise RuntimeError(f"could not download {url}")


def load_hospitals(state_usps: str | None = None, geocoded_only: bool = True):
    import pandas as pd

    df = pd.read_csv(HOSPITALS_CSV, dtype={"facility_id": str, "zip": str})
    if geocoded_only:
        df = df[df["lat"].notna() & df["lon"].notna() & ~df["exclude"].fillna(False).astype(bool)]
    if state_usps:
        df = df[df["state"] == state_usps]
    return df.reset_index(drop=True)


# ---------------------------------------------------------------- hospitals for a state run
CATEGORY = {
    "Acute Care Hospitals": "general_acute",
    "Critical Access Hospitals": "critical_access",
    "Childrens": "childrens",
    "Psychiatric": "psychiatric",
    "Acute Care - Veterans Administration": "federal",
    "Acute Care - Department of Defense": "federal",
}


def hospital_category(hospital_type) -> str:
    return CATEGORY.get(str(hospital_type).strip(), "other")


def is_er(v) -> bool:
    return str(v).strip().lower() in ("yes", "true", "y")


def destination_hospitals(state_id: str, cfg: dict | None = None):
    """Hospitals routed in a state's run.

    in_state = True : hospitals located in the state. They get full service areas, and every
                      grid cell (also cells across the border) is routed to them.
    in_state = False: hospitals in other states within straight-line reach of the state
                      boundary (only if include_border_hospitals). Only the state's own
                      residents (cells inside the state) are routed to them, so access for
                      residents near the border is complete. No service areas are made for them.
    """
    import geopandas as gpd

    cfg = cfg or settings()
    info = state_info(state_id)
    allh = load_hospitals()
    allh["in_state"] = allh["state"] == info["usps"]
    allh["category"] = allh["hospital_type"].map(hospital_category)
    allh["er"] = allh["emergency_services"].map(is_er)
    if not cfg.get("include_border_hospitals", False):
        return allh[allh["in_state"]].reset_index(drop=True)
    state = gpd.read_file(state_dir(state_id) / "state.geojson").to_crs("EPSG:5070")
    pts = gpd.GeoSeries(gpd.points_from_xy(allh["lon"], allh["lat"]), crs="EPSG:4326").to_crs("EPSG:5070")
    dist_km = pts.distance(state.geometry.union_all()).to_numpy() / 1000
    keep = allh["in_state"].to_numpy() | (dist_km <= reach_km(cfg))
    out = allh[keep].copy()
    out["km_to_state"] = dist_km[keep].round(1)
    return out.reset_index(drop=True)
