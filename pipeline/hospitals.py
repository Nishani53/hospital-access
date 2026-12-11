"""Step 1: national hospital list.

Downloads the CMS "Hospital General Information" file (Care Compare), geocodes every
address with the free U.S. Census Geocoder (batch API), applies manual fixes from
config/hospital_overrides.csv, and writes data/hospitals/hospitals_us.csv.

The national list is needed even when only one state is processed, because the
website uses hospitals in not-yet-processed states to tell users where results
are still incomplete (see site_data.py).

Usage:  python -m pipeline.hospitals [--force]
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import time
from datetime import datetime, timezone

import pandas as pd
import requests

from .common import CONFIG, HOSPITALS_CSV, log, read_json, settings, write_json

CENSUS_BATCH_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"

# CMS column names have changed over the years; map several spellings to one name.
ALIASES = {
    "facility_id": ["facility_id", "provider_id", "ccn", "cms_certification_number_ccn"],
    "name": ["facility_name", "hospital_name"],
    "address": ["address", "address_line_1"],
    "city": ["city_town", "citytown", "city"],
    "state": ["state"],
    "zip": ["zip_code", "zip"],
    "county": ["county_parish", "countyparish", "county_name", "county"],
    "phone": ["telephone_number", "phone_number"],
    "hospital_type": ["hospital_type"],
    "ownership": ["hospital_ownership"],
    "emergency_services": ["emergency_services"],
    "birthing_friendly": ["meets_criteria_for_birthing_friendly_designation"],
    "overall_rating": ["hospital_overall_rating"],
}


def _norm(col: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", col.strip().lower()).strip("_")


def cms_download_url(dataset_id: str) -> tuple[str, str | None]:
    meta = requests.get(
        f"https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/{dataset_id}",
        timeout=60).json()
    urls = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "downloadURL" and isinstance(v, str):
                    urls.append(v)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(meta)
    csvs = [u for u in urls if u.lower().endswith(".csv")]
    if not csvs:
        raise RuntimeError("no CSV download URL in CMS metastore response")
    return csvs[0], meta.get("modified")


UA = "hospital-access research pipeline (https://github.com/Nishani53/hospital-access)"
LOCAL_CMS = HOSPITALS_CSV.parent / "cms_hospital_general_information.csv"


def cms_via_api(dataset_id: str, page: int = 1000) -> pd.DataFrame:
    """CMS Provider Data datastore API (JSON, paginated): the documented way to read
    this dataset from a program."""
    url = f"https://data.cms.gov/provider-data/api/1/datastore/query/{dataset_id}/0"
    rows, offset, total = [], 0, None
    while True:
        params = {"limit": page, "offset": offset, "count": "true", "results": "true",
                  "schema": "false", "keys": "true"}
        r = requests.get(url, params=params, timeout=120, headers={"User-Agent": UA})
        r.raise_for_status()
        j = r.json()
        batch = j.get("results", [])
        total = j.get("count", total)
        rows += batch
        offset += len(batch)
        log.info("CMS API: %s / %s rows", offset, total)
        if not batch or (total is not None and offset >= int(total)):
            break
    return pd.DataFrame(rows, dtype=str)


def load_cms(dataset_id: str) -> tuple[pd.DataFrame, str, str | None]:
    url, modified = cms_download_url(dataset_id)
    log.info("CMS dataset file: %s (modified %s)", url, modified)
    try:
        raw = cms_via_api(dataset_id)
        source = f"https://data.cms.gov/provider-data/api/1/datastore/query/{dataset_id}/0"
    except Exception as e:  # noqa: BLE001
        if not LOCAL_CMS.exists():
            raise SystemExit(
                f"Could not read the CMS hospital list through its API ({e}).\n"
                f"Fallback: download the CSV in a web browser from https://data.cms.gov/provider-data/dataset/{dataset_id} "
                f"and commit it to the repository as {LOCAL_CMS.relative_to(HOSPITALS_CSV.parents[2])}")
        log.warning("CMS API failed (%s); using the committed file %s", e, LOCAL_CMS.name)
        raw = pd.read_csv(LOCAL_CMS, dtype=str, encoding_errors="replace")
        source = f"{LOCAL_CMS.name} (downloaded manually from data.cms.gov)"
    raw.columns = [_norm(c) for c in raw.columns]
    out = pd.DataFrame()
    for target, options in ALIASES.items():
        found = next((c for c in options if c in raw.columns), None)
        out[target] = raw[found].str.strip() if found else None
    if out["facility_id"].isna().all() or out["address"].isna().all():
        raise RuntimeError(f"unexpected CMS columns: {list(raw.columns)[:20]}")
    out["zip"] = out["zip"].str[:5].str.zfill(5)
    out = out.drop_duplicates("facility_id").reset_index(drop=True)
    log.info("CMS hospitals: %s rows from %s", len(out), source)
    return out, source, modified


def geocode_batch(df: pd.DataFrame, benchmark: str, chunk: int = 1000) -> pd.DataFrame:
    """Census batch geocoder: up to 10,000 rows per request; we send 1,000 at a time."""
    results = []
    for start in range(0, len(df), chunk):
        part = df.iloc[start:start + chunk]
        buf = io.StringIO()
        w = csv.writer(buf)
        for r in part.itertuples():
            w.writerow([r.facility_id, r.address or "", r.city or "", r.state or "", r.zip or ""])
        for attempt in range(1, 5):
            try:
                resp = requests.post(
                    CENSUS_BATCH_URL,
                    files={"addressFile": ("addresses.csv", buf.getvalue(), "text/csv")},
                    data={"benchmark": benchmark},
                    timeout=900,
                )
                resp.raise_for_status()
                break
            except Exception as e:  # noqa: BLE001
                log.warning("geocoder attempt %s failed: %s", attempt, e)
                time.sleep(30 * attempt)
        else:
            raise RuntimeError("Census geocoder failed repeatedly")
        for row in csv.reader(io.StringIO(resp.text)):
            if not row:
                continue
            fid = row[0]
            status = row[2] if len(row) > 2 else "No_Match"
            lat = lon = None
            matched = None
            if status in ("Match", "Tie") and len(row) > 5 and row[5]:
                lon_s, lat_s = row[5].split(",")
                lon, lat = float(lon_s), float(lat_s)
                matched = row[4]
            results.append({"facility_id": fid, "geocode_status": status,
                            "geocode_match_type": row[3] if len(row) > 3 else None,
                            "matched_address": matched, "lat": lat, "lon": lon})
        log.info("geocoded %s / %s", min(start + chunk, len(df)), len(df))
    return pd.DataFrame(results)


CENSUS_ONELINE_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"


def geocode_one(address: str, usps: str, benchmark: str):
    """Geocode one free-text address: Census Geocoder first, then OpenStreetMap Nominatim.
    Returns (lat, lon, source) or None."""
    try:
        r = requests.get(CENSUS_ONELINE_URL, params={"address": address, "benchmark": benchmark, "format": "json"},
                         timeout=60, headers={"User-Agent": UA})
        r.raise_for_status()
        matches = r.json().get("result", {}).get("addressMatches", [])
        if matches:
            c = matches[0]["coordinates"]
            return float(c["y"]), float(c["x"]), "Override_address_census"
    except Exception as e:  # noqa: BLE001
        log.warning("Census one-line geocoder failed for %r: %s", address, e)
    hit = _nominatim({"q": address}, usps)
    if hit:
        return hit[0], hit[1], "Override_address_osm"
    return None


def apply_overrides(df: pd.DataFrame) -> pd.DataFrame:
    """Manual fixes from config/hospital_overrides.csv, per hospital (facility_id):
      lat + lon   -> use these coordinates
      address     -> geocode this address instead of the CMS one; several addresses can be
                     given separated by '|' and are tried in order
      exclude = 1 -> leave the hospital out
    """
    df["exclude"] = False
    path = CONFIG / "hospital_overrides.csv"
    ov = pd.read_csv(path, dtype={"facility_id": str, "address": str})
    benchmark = settings()["census_geocoder_benchmark"]
    for r in ov.itertuples():
        m = df["facility_id"] == r.facility_id
        if not m.any():
            log.warning("override for unknown facility %s", r.facility_id)
            continue
        if pd.notna(r.lat) and pd.notna(r.lon):
            df.loc[m, ["lat", "lon"]] = [float(r.lat), float(r.lon)]
            df.loc[m, "geocode_status"] = "Manual"
        elif pd.notna(getattr(r, "address", None)) and str(r.address).strip():
            usps = df.loc[m, "state"].iloc[0]
            for addr in [a.strip() for a in str(r.address).split("|") if a.strip()]:
                hit = geocode_one(addr, usps, benchmark)
                if hit:
                    df.loc[m, ["lat", "lon"]] = [hit[0], hit[1]]
                    df.loc[m, "geocode_status"] = hit[2]
                    df.loc[m, "override_address_used"] = addr
                    log.info("override address for %s geocoded: %s -> %.5f, %.5f (%s)",
                             r.facility_id, addr, hit[0], hit[1], hit[2])
                    break
            else:
                log.warning("NOT LOCATED: override address(es) for %s could not be geocoded: %s",
                            r.facility_id, r.address)
        if str(r.exclude).strip().lower() in ("1", "1.0", "true", "yes"):
            df.loc[m, "exclude"] = True
        if pd.notna(r.note):
            df.loc[m, "override_note"] = r.note
    return df


NOMINATIM = "https://nominatim.openstreetmap.org/search"


def _nominatim(params: dict, usps: str):
    """One Nominatim request (max 1 per second, per the OSMF usage policy).
    Returns (lat, lon) only if the result is in the expected state."""
    p = {**params, "format": "jsonv2", "limit": 3, "countrycodes": "us", "addressdetails": 1}
    time.sleep(1.1)
    try:
        r = requests.get(NOMINATIM, params=p, timeout=30, headers={"User-Agent": UA})
        r.raise_for_status()
        for hit in r.json():
            if hit.get("address", {}).get("ISO3166-2-lvl4") == f"US-{usps}":
                return float(hit["lat"]), float(hit["lon"])
    except Exception as e:  # noqa: BLE001
        log.warning("Nominatim request failed: %s", e)
    return None


def fill_missing(df: pd.DataFrame, first_state: str | None, minutes: float, priority: list | None = None) -> int:
    """Second try for addresses the Census geocoder could not match, using OpenStreetMap's
    Nominatim: (1) structured address, (2) hospital name + town (finds amenity=hospital),
    (3) free-text address. Hospitals of `first_state` go first; then others until `minutes`
    run out. Each hospital is tried once; results are kept in the committed CSV."""
    if "fallback_tried" not in df.columns:
        df["fallback_tried"] = False
    df["fallback_tried"] = df["fallback_tried"].fillna(False).astype(bool)
    todo = df[df["lat"].isna() & ~df["fallback_tried"]].copy()
    if todo.empty:
        return 0
    prio = [first_state] + [p for p in (priority or []) if p != first_state]
    rank = {st: k for k, st in enumerate(prio)}
    todo["rank"] = todo["state"].map(rank).fillna(len(prio))
    todo = todo.sort_values("rank")
    stop, found = time.time() + minutes * 60, 0
    for idx, r in todo.iterrows():
        # the state and its neighbours are always done; other states only while time remains
        if r["state"] not in rank and time.time() > stop:
            break
        tries = [
            ("Nominatim_address", {"street": r["address"], "city": r["city"], "state": r["state"], "postalcode": r["zip"]}),
            ("Nominatim_name", {"q": f"{r['name']}, {r['city']}, {r['state']}"}),
            ("Nominatim_text", {"q": f"{r['address']}, {r['city']}, {r['state']} {r['zip']}"}),
        ]
        for label, params in tries:
            hit = _nominatim(params, r["state"])
            if hit:
                df.loc[idx, ["lat", "lon"]] = hit
                df.loc[idx, "geocode_status"] = label
                found += 1
                break
        df.loc[idx, "fallback_tried"] = True
    left = df[df["lat"].isna()]
    log.info("fallback geocoding: found %s; still missing %s (%s in %s and its neighbours)", found, len(left),
             int(left["state"].isin(prio).sum()), first_state)
    for r in left[left["state"].isin(prio)].itertuples():
        log.warning("NOT LOCATED: %s %s, %s, %s -> add to config/hospital_overrides.csv",
                    r.facility_id, r.name, r.address, r.city)
    return found


def save(df: pd.DataFrame, meta: dict):
    HOSPITALS_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(HOSPITALS_CSV, index=False)
    meta["rows"] = len(df)
    meta["geocode_status"] = df["geocode_status"].fillna("missing").value_counts().to_dict()
    meta["fallback_geocoder"] = "OpenStreetMap Nominatim (for Census No_Match), 1 request/s"
    write_json(HOSPITALS_CSV.with_suffix(".meta.json"), meta)
    log.info("hospital list: %s rows; geocode status: %s", len(df), meta["geocode_status"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="refresh even if the file is recent")
    ap.add_argument("--state", default=None, help="state id being processed (its hospitals are geocoded first)")
    ap.add_argument("--fallback-minutes", type=float, default=15)
    args = ap.parse_args()
    cfg = settings()
    usps, neighbors = None, []
    if args.state:
        from .common import state_info
        info = state_info(args.state)
        usps, neighbors = info["usps"], info.get("neighbors", [])
    meta_path = HOSPITALS_CSV.with_suffix(".meta.json")
    meta = read_json(meta_path, {})
    fresh = False
    if HOSPITALS_CSV.exists() and not args.force and meta.get("built_at"):
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(meta["built_at"])).days
        fresh = age < cfg["hospital_refresh_days"]
        if fresh:
            log.info("hospital list is %s days old; keeping it (use --force to refresh)", age)

    if fresh:
        df = pd.read_csv(HOSPITALS_CSV, dtype={"facility_id": str, "zip": str})
    else:
        cms, url, modified = load_cms(cfg["cms_dataset_id"])
        geo = geocode_batch(cms, cfg["census_geocoder_benchmark"])
        df = cms.merge(geo, on="facility_id", how="left")
        meta = {
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cms_source_url": url,
            "cms_modified": modified,
            "geocoder": f"U.S. Census Geocoder batch API, benchmark {cfg['census_geocoder_benchmark']}",
        }
    fill_missing(df, usps, args.fallback_minutes, neighbors)
    df = apply_overrides(df)
    save(df, meta)


if __name__ == "__main__":
    main()
