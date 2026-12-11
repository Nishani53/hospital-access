"""Step 2: road network for one state.

1. State boundary (Census cartographic boundary file) + buffer (settings: network_buffer_km).
2. Pick the OpenStreetMap extracts (Geofabrik: US states, Canadian provinces, Mexico)
   that touch the buffer.
3. For each extract: download -> clip to the buffer -> keep only roads, ferries and
   turn restrictions -> delete the raw file (saves disk on the GitHub runner).
4. Merge into work/<state>/osrm/region.osm.pbf, ready for OSRM.

Needs the `osmium` command-line tool (apt install osmium-tool).
Usage:  python -m pipeline.network --state michigan
"""
from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd

from .common import WORK, download, log, settings, state_dir, state_info, states_config, write_json

ALBERS = "EPSG:5070"  # equal-area, metres, good for the lower 48

CAR_HIGHWAYS = [
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
    "residential", "living_street", "service", "road",
]


def run(cmd: list[str]):
    log.info("$ %s", " ".join(map(str, cmd)))
    subprocess.run(cmd, check=True)


def state_geometry(cfg: dict, usps: str) -> gpd.GeoDataFrame:
    z = download(cfg["census_states_url"], WORK / "cache" / "cb_states.zip")
    states = gpd.read_file(f"zip://{z}")
    st = states[states["STUSPS"] == usps]
    if st.empty:
        raise SystemExit(f"{usps} not found in Census state file")
    return st.to_crs("EPSG:4326")


def buffer_polygon(state: gpd.GeoDataFrame, km: float) -> gpd.GeoDataFrame:
    b = state.to_crs(ALBERS).buffer(km * 1000).to_crs("EPSG:4326")
    return gpd.GeoDataFrame(geometry=[b.union_all()], crs="EPSG:4326")


def choose_extracts(cfg: dict, state_id: str, buf: gpd.GeoDataFrame) -> list[str]:
    """Return Geofabrik paths like 'north-america/us/ohio' whose area touches the buffer."""
    try:
        idx_path = download(cfg["geofabrik_index_url"], WORK / "cache" / "geofabrik-index-v1.json")
        idx = gpd.read_file(idx_path)
        parents = ["us", "canada"] if cfg.get("include_canada", False) else ["us"]
        keep = idx[idx["parent"].isin(parents) | ((idx["id"] == "mexico") & cfg.get("include_canada", False))]
        hits = keep[keep.intersects(buf.geometry.iloc[0])]
        base = cfg["geofabrik_base_url"].rstrip("/") + "/"
        paths = []
        for urls in hits["urls"]:
            pbf = (urls if isinstance(urls, dict) else json.loads(urls))["pbf"]
            paths.append(pbf.replace(base, "").replace("-latest.osm.pbf", ""))
        if paths:
            return sorted(paths)
        raise RuntimeError("no extracts matched")
    except Exception as e:  # noqa: BLE001
        fb = states_config().get("extract_fallback", {}).get(state_id)
        if not fb:
            raise
        log.warning("automatic extract selection failed (%s); using fallback list", e)
        return fb


def osm_timestamp(pbf: Path) -> str | None:
    try:
        out = subprocess.run(["osmium", "fileinfo", "-g", "header.option.osmosis_replication_timestamp",
                              str(pbf)], capture_output=True, text=True, check=True).stdout.strip()
        return out or None
    except Exception:  # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    args = ap.parse_args()
    cfg = settings()
    info = state_info(args.state)
    sdir = state_dir(args.state)
    odir = sdir / "osrm"
    odir.mkdir(exist_ok=True)
    final = odir / "region.osm.pbf"
    if final.exists():
        log.info("network already built: %s", final)
        return

    state = state_geometry(cfg, info["usps"])
    state.to_file(sdir / "state.geojson", driver="GeoJSON")
    buf = buffer_polygon(state, cfg["network_buffer_km"])
    buf_path = sdir / "buffer.geojson"
    buf.to_file(buf_path, driver="GeoJSON")

    extracts = choose_extracts(cfg, args.state, buf)
    log.info("extracts: %s", extracts)
    parts, meta = [], []
    tmp = sdir / "tmp"
    tmp.mkdir(exist_ok=True)
    for path in extracts:
        name = path.split("/")[-1]
        raw = download(f"{cfg['geofabrik_base_url'].rstrip('/')}/{path}-latest.osm.pbf", tmp / f"{name}.osm.pbf")
        ts = osm_timestamp(raw)
        clipped = tmp / f"{name}.clip.osm.pbf"
        roads = tmp / f"{name}.roads.osm.pbf"
        run(["osmium", "extract", "-p", str(buf_path), "-s", "complete_ways", "--overwrite",
             "-o", str(clipped), str(raw)])
        raw.unlink()
        # Keep only what a car can use. Footways, paths, tracks, cycleways, and parking
        # aisles/driveways are dropped: they are not needed for hospital drive times and
        # they roughly double OSRM's memory use (the first Michigan run ran out of memory).
        cars = tmp / f"{name}.cars.osm.pbf"
        run(["osmium", "tags-filter", "--overwrite", "-o", str(cars), str(clipped),
             "w/highway=" + ",".join(CAR_HIGHWAYS), "w/route=ferry", "r/type=restriction"])
        clipped.unlink()
        run(["osmium", "tags-filter", "--overwrite", "-i", "-o", str(roads), str(cars),
             "w/service=parking_aisle,driveway,drive-through"])
        cars.unlink()
        parts.append(roads)
        meta.append({"extract": path, "osm_timestamp": ts, "roads_mb": round(roads.stat().st_size / 1e6, 1)})

    run(["osmium", "merge", "--overwrite", "-o", str(final), *map(str, parts)])
    for p in parts:
        p.unlink()
    write_json(sdir / "network_meta.json", {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "buffer_km": cfg["network_buffer_km"],
        "extracts": meta,
        "region_mb": round(final.stat().st_size / 1e6, 1),
    })
    log.info("network ready: %s (%.0f MB)", final, final.stat().st_size / 1e6)


if __name__ == "__main__":
    main()
