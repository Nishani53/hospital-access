"""Downloads of the outside data used by the analyses (all free, public).

Every function caches its result in work/analysis/_cache/, so a file is downloaded once.
Tests put small synthetic files in that folder to run without internet.
"""
from __future__ import annotations

import io
import os
import re
from functools import lru_cache
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

from pipeline.common import WORK, download, log, settings
from .common import acfg

CACHE = WORK / "analysis" / "_cache"
UA = "hospital-access research analysis (https://gh.ali360.cloudns.ch/Nishani53/hospital-access)"


def _cache(name: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / name


# ---------------------------------------------------------------- Census
def census_blocks(fips: str) -> pd.DataFrame:
    """2020 Census blocks with population > 0 (TIGER/Line TABBLOCK20: POP20 and internal point)."""
    p = _cache(f"blocks_{fips}.parquet")
    if p.exists():
        return pd.read_parquet(p)
    z = download(settings()["census_blocks_url"].format(fips=fips), WORK / "cache" / f"tabblock20_{fips}.zip")
    b = gpd.read_file(f"zip://{z}", columns=["GEOID20", "INTPTLAT20", "INTPTLON20", "POP20"], ignore_geometry=True)
    b = b[b["POP20"].astype(int) > 0]
    out = pd.DataFrame({
        "geoid": b["GEOID20"].astype(str),
        "pop": b["POP20"].astype(int),
        "lat": b["INTPTLAT20"].astype(float),
        "lon": b["INTPTLON20"].astype(float),
    })
    out["tract"] = out["geoid"].str[:11]
    out["county"] = out["geoid"].str[:5]
    out.to_parquet(p, index=False)
    return out


@lru_cache(maxsize=1)
def _urban_areas():
    p = _cache("urban_areas.parquet")
    if p.exists():
        return gpd.read_parquet(p)
    z = download(acfg()["urban_areas_url"], _cache("uac20.zip"))
    ua = gpd.read_file(f"zip://{z}")[["geometry"]].to_crs("EPSG:4326")
    ua.to_parquet(p)
    return ua


def urban_flags(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """True if the point lies in a 2020 Census Urban Area."""
    ua = _urban_areas()
    pts = gpd.GeoDataFrame(geometry=gpd.points_from_xy(lon, lat), crs="EPSG:4326")
    hit = gpd.sjoin(pts, ua, how="left", predicate="within")
    flag = ~hit.groupby(level=0)["index_right"].first().isna()
    return flag.reindex(range(len(lat))).fillna(False).to_numpy()


def tract_centroids(fips: str) -> pd.DataFrame:
    """2020 population-weighted tract centres (Census Centers of Population)."""
    p = _cache(f"tract_centroids_{fips}.parquet")
    if p.exists():
        return pd.read_parquet(p)
    r = requests.get(acfg()["tract_centroids_url"].format(fips=fips), timeout=120, headers={"User-Agent": UA})
    r.raise_for_status()
    t = pd.read_csv(io.StringIO(r.content.decode("utf-8-sig")), dtype=str)
    t.columns = [c.strip().upper() for c in t.columns]
    out = pd.DataFrame({
        "tract": t["STATEFP"] + t["COUNTYFP"] + t["TRACTCE"],
        "pop": t["POPULATION"].astype(int),
        "lat": t["LATITUDE"].astype(float),
        "lon": t["LONGITUDE"].astype(float),
    })
    out.to_parquet(p, index=False)
    return out


ACS_VARS = {
    "pop_total": ["B01003_001E"],
    "age65": ["B01001_020E", "B01001_021E", "B01001_022E", "B01001_023E", "B01001_024E", "B01001_025E",
              "B01001_044E", "B01001_045E", "B01001_046E", "B01001_047E", "B01001_048E", "B01001_049E"],
    "pov_universe": ["C17002_001E"],
    "below_poverty": ["C17002_002E", "C17002_003E"],
    "hh_total": ["B25044_001E"],
    "hh_no_vehicle": ["B25044_003E", "B25044_010E"],
    "ins_universe": ["B27010_001E"],
    "uninsured": ["B27010_017E", "B27010_033E", "B27010_050E", "B27010_066E"],
    "race_universe": ["B03002_001E"],
    "nh_white": ["B03002_003E"],
    "median_income": ["B19013_001E"],
}


def acs_tracts(fips: str, year: int) -> pd.DataFrame:
    """ACS 5-year tract estimates for the equity analysis (Census API; no key needed)."""
    p = _cache(f"acs_{year}_{fips}.parquet")
    if p.exists():
        return pd.read_parquet(p)
    cols = sorted({v for vs in ACS_VARS.values() for v in vs})
    url = acfg()["acs_url"].format(year=year)
    key = os.environ.get("CENSUS_API_KEY", "").strip()
    frames = []
    for k in range(0, len(cols), 45):  # API limit: 50 variables per call
        j = None
        for geo in ({"for": "tract:*", "in": f"state:{fips}"}, {"for": "tract:*", "in": [f"state:{fips}", "county:*"]}):
            params = {"get": ",".join(cols[k:k + 45]), **geo}
            if key:
                params["key"] = key
            for attempt in range(1, 4):
                r = requests.get(url, params=params, timeout=180, headers={"User-Agent": UA})
                try:
                    r.raise_for_status()
                    j = r.json()
                    break
                except Exception:  # noqa: BLE001
                    log.warning("ACS request failed (status %s, attempt %s): %s", r.status_code, attempt,
                                r.text[:300].replace("\n", " "))
                    import time
                    time.sleep(10 * attempt)
            if j:
                break
        if not j:
            raise RuntimeError("Census API gave no data. Add a free Census API key as the repository secret "
                               "CENSUS_API_KEY (https://api.census.gov/data/key_signup.html) and run again.")
        df = pd.DataFrame(j[1:], columns=j[0])
        df["tract"] = df["state"] + df["county"] + df["tract"]
        frames.append(df.drop(columns=["state", "county"]).set_index("tract"))
    raw = pd.concat(frames, axis=1).apply(pd.to_numeric, errors="coerce")
    raw[raw < 0] = np.nan                       # ACS uses large negative codes for missing values
    out = pd.DataFrame(index=raw.index)
    for k, vs in ACS_VARS.items():
        out[k] = raw[vs].sum(axis=1, min_count=1) if k != "median_income" else raw[vs[0]]
    out = out.reset_index()
    out.to_parquet(p, index=False)
    return out


# ---------------------------------------------------------------- OpenTimes
def opentimes(fips: str) -> pd.DataFrame:
    """OpenTimes car travel times between tracts, for origins in the state (columns origin, dest, minutes)."""
    p = _cache(f"opentimes_{fips}.parquet")
    if p.exists():
        return pd.read_parquet(p)
    c = acfg()
    parts = []
    for part in range(0, 50):
        url = c["opentimes_url"].format(version=c["opentimes_version"], year=c["opentimes_year"], fips=fips, part=part)
        r = requests.get(url, timeout=600, headers={"User-Agent": UA})
        if r.status_code == 404:
            break
        r.raise_for_status()
        d = pd.read_parquet(io.BytesIO(r.content), columns=["origin_id", "destination_id", "duration_sec"])
        parts.append(d)
        log.info("OpenTimes part %s: %s rows", part, f"{len(d):,}")
    if not parts:
        raise RuntimeError("no OpenTimes files found")
    ot = pd.concat(parts, ignore_index=True)
    out = pd.DataFrame({"origin": ot["origin_id"].astype(str), "dest": ot["destination_id"].astype(str),
                        "minutes": ot["duration_sec"].astype(float) / 60.0})
    out.to_parquet(p, index=False)
    return out


# ---------------------------------------------------------------- CMS Provider of Services file
POS_ALIASES = {
    "ccn": ["PRVDR_NUM"],
    "category": ["PRVDR_CTGRY_CD"],
    "subtype": ["PRVDR_CTGRY_SBTYP_CD"],
    "name": ["FAC_NAME"],
    "address": ["ST_ADR"],
    "city": ["CITY_NAME"],
    "state": ["STATE_CD"],
    "zip": ["ZIP_CD"],
    "beds_certified": ["CRTFD_BED_CNT"],
    "beds_total": ["BED_CNT"],
    "term_code": ["PGM_TRMNTN_CD"],
    "term_date": ["TRMNTN_EXPRTN_DT"],
    "start_date": ["ORGNL_PRTCPTN_DT"],
}


def _pos_api_url() -> tuple[str, str]:
    """Latest Provider of Services release on the CMS data API (listed in the catalog.data.gov packages)."""
    c = acfg()
    if c.get("pos_api_url"):
        return c["pos_api_url"], "configured"
    best = None
    for pkg in c["pos_packages"]:
        try:
            r = requests.get("https://catalog.data.gov/api/3/action/package_show", params={"id": pkg},
                             timeout=60, headers={"User-Agent": UA})
            r.raise_for_status()
            resources = r.json().get("result", {}).get("resources", [])
        except Exception as e:  # noqa: BLE001
            log.warning("catalog lookup failed for %s: %s", pkg, e)
            continue
        for res in resources:
            url, name = res.get("url", ""), res.get("name", "")
            m = re.search(r"(\d{4}-\d{2}-\d{2})", name)
            if "data-api/v1/dataset/" in url and m and (best is None or m.group(1) > best[0]):
                best = (m.group(1), url.replace("http://", "https://"))
    if best:
        return best[1], best[0]
    log.warning("catalog lookup gave nothing; using pos_api_fallback from config/analysis.yml")
    return c["pos_api_fallback"], "fallback"


def _pos_rows(url: str) -> pd.DataFrame:
    """Page through the CMS data API (5,000 rows per request), hospitals only (category 01)."""
    rows, offset, size = [], 0, 5000
    use_filter = True
    while True:
        params = {"size": size, "offset": offset}
        if use_filter:
            params["filter[PRVDR_CTGRY_CD]"] = "01"
        for attempt in range(1, 5):
            try:
                r = requests.get(url, params=params, timeout=300, headers={"User-Agent": UA})
                r.raise_for_status()
                batch = r.json()
                break
            except Exception as e:  # noqa: BLE001
                log.warning("POS request failed (%s/4): %s", attempt, e)
                import time
                time.sleep(15 * attempt)
        else:
            raise RuntimeError(f"CMS data API failed: {url}")
        if offset == 0 and use_filter and not batch:
            log.warning("filter returned nothing; reading all providers")
            use_filter = False
            continue
        rows += batch
        offset += len(batch)
        if len(batch) < size:
            break
    log.info("POS: %s rows", f"{len(rows):,}")
    return pd.DataFrame(rows, dtype=str)


def pos_hospitals() -> pd.DataFrame:
    """Hospitals (category 01) from the latest CMS Provider of Services file, active and terminated."""
    p = _cache("pos_hospitals.parquet")
    if p.exists():
        return pd.read_parquet(p)
    c = acfg()
    if c.get("pos_csv_url"):
        url, when = c["pos_csv_url"], "configured CSV"
        r = requests.get(url, timeout=900, headers={"User-Agent": UA})
        r.raise_for_status()
        raw = pd.read_csv(io.BytesIO(r.content), dtype=str, encoding_errors="replace", low_memory=False)
    else:
        url, when = _pos_api_url()
        log.info("Provider of Services file (%s): %s", when, url)
        raw = _pos_rows(url)
    raw.columns = [c.strip().upper() for c in raw.columns]
    out = pd.DataFrame()
    for k, opts in POS_ALIASES.items():
        col = next((o for o in opts if o in raw.columns), None)
        out[k] = raw[col].astype(str).str.strip() if col else None
    if out["ccn"].isna().all():
        raise RuntimeError(f"unexpected POS columns: {list(raw.columns)[:15]}")
    out = out[out["category"].str.lstrip("0") == "1"].copy()
    for k in ("term_date", "start_date"):
        out[k] = pd.to_datetime(out[k], format="%Y%m%d", errors="coerce")
    for k in ("beds_certified", "beds_total"):
        out[k] = pd.to_numeric(out[k], errors="coerce")
    out["subtype"] = out["subtype"].str.zfill(2)
    out["zip"] = out["zip"].str[:5]
    out["active"] = out["term_code"].fillna("").str.zfill(2) == "00"
    out.to_parquet(p, index=False)
    (_cache("pos_source.txt")).write_text(f"{when}\n{url}\n")
    log.info("POS hospitals: %s (%s active)", len(out), int(out["active"].sum()))
    return out


# ---------------------------------------------------------------- map boundaries
def boundaries():
    s = _cache("states_500k.parquet")
    c = _cache("counties_500k.parquet")
    if not s.exists():
        z = download(acfg()["states_500k_url"], _cache("states_500k.zip"))
        gpd.read_file(f"zip://{z}").to_parquet(s)
    if not c.exists():
        z = download(acfg()["counties_500k_url"], _cache("counties_500k.zip"))
        gpd.read_file(f"zip://{z}").to_parquet(c)
    return gpd.read_parquet(s), gpd.read_parquet(c)
