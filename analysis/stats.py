"""All manuscript tables (results/<state>/tables/*.csv) and a key-numbers summary (summary.md).

T1  hospitals            hospitals routed, by category, emergency department, in-state/border, beds
T2  coverage             % of residents within 10..120 min of the nearest hospital, by hospital group
T2b coverage_urban_rural urban vs rural residents (2020 Census Urban Areas)
T3  equity               % beyond 30/60 min and median time for population subgroups (ACS)
T3b tract_access         tract-level access and covariates;  T3c tract_regression (OLS, HC1 errors)
T4  validation           agreement with OpenTimes (engine level and product level)
T5  sensitivity          congestion, border hospitals, spatial aggregation (block / res-9), road access
T6  closures             hospitals closed since the baseline date; T6b access then vs now
T7  competition          residents by number of hospitals reachable; T7b hospital-level overlap
T8  capacity_2sfca       enhanced 2SFCA accessibility (beds per 1,000), urban/rural
T9  counties             county summary

Usage: python -m analysis.stats --state michigan
"""
from __future__ import annotations

import argparse
import json
import traceback

import h3
import numpy as np
import pandas as pd

from pipeline.common import haversine_km, log, settings, state_info

from . import sources
from .common import (GROUP_LABELS, INF, acfg, block_minutes, blocks, count_within, group_ids, load_release,
                     nearest_by_cell, results_dir, save_table, weighted_quantile, work_dir)

GROUPS = ["any_hospital", "general_acute_incl_cah", "general_acute_with_er", "critical_access",
          "any_hospital_in_state_only"]


class Ctx:
    """Everything the tables share, computed once."""

    def __init__(self, state: str):
        self.state = state
        self.cfg, self.acfg = settings(), acfg()
        self.info = state_info(state)
        self.rel = load_release(state)
        self.hosp = self.rel["hosp"]
        self.times = self.rel["times"]
        self.b = blocks(state, self.rel)
        self.w = self.b["pop"].to_numpy(dtype=float)
        self.total = self.w.sum()
        self.instate = set(self.rel["cells"].loc[self.rel["cells"]["in_state"], "cell"])
        self.ids = {g: group_ids(self.hosp, g) for g in GROUPS}
        self.nearest = {g: nearest_by_cell(self.times, self.ids[g], self.instate) for g in GROUPS}
        self.m = {g: block_minutes(self.b, self.nearest[g]) for g in GROUPS}
        self.main = self.acfg["main_group"]
        self.key = {}          # key numbers for summary.md
        self._pos = None

    def pos(self):
        if self._pos is None:
            self._pos = sources.pos_hospitals()
        return self._pos

    def share(self, m, mask=None, w=None):
        w = self.w if w is None else w
        if mask is not None:
            w = w * mask
        return lambda b: 100 * float((w * (m <= b)).sum() / w.sum()) if w.sum() else float("nan")


def _stats_row(m, w):
    fin = m < INF
    return {
        "median_min": round(weighted_quantile(np.where(fin, m, 999), w, 0.5), 1),
        "p90_min": round(weighted_quantile(np.where(fin, m, 999), w, 0.9), 1),
        "mean_min_reachable": round(float((m[fin] * w[fin]).sum() / w[fin].sum()), 1) if w[fin].sum() else None,
        "pct_none_within_120": round(100 * float(w[~fin].sum() / w.sum()), 2),
    }


# ---------------------------------------------------------------- T1
def t1_hospitals(c: Ctx):
    h = c.hosp.copy()
    try:
        pos = c.pos()[["ccn", "beds_certified", "beds_total", "start_date"]].rename(columns={"ccn": "facility_id"})
        h = h.merge(pos, on="facility_id", how="left")
        h["beds"] = h["beds_certified"].fillna(h["beds_total"])
    except Exception as e:  # noqa: BLE001
        log.warning("no bed counts: %s", e)
        h["beds"] = np.nan
    h["location"] = np.where(h["in_state"], c.info["usps"], "neighbouring state")
    t = h.groupby(["location", "category"]).agg(
        hospitals=("facility_id", "size"), with_emergency_department=("er", "sum"),
        beds=("beds", "sum"), median_beds=("beds", "median")).reset_index()
    save_table(c.state, "T1_hospitals", t)
    keep = ["facility_id", "name", "address", "city", "state", "hospital_type", "category", "er", "in_state",
            "beds", "lat", "lon", "geocode_status", "snap_m"]
    save_table(c.state, "T1b_hospital_list", h[[k for k in keep if k in h]])
    c.hosp_beds = h.set_index("facility_id")["beds"]
    c.key["hospitals_in_state"] = int(h["in_state"].sum())
    c.key["border_hospitals"] = int((~h["in_state"]).sum())


# ---------------------------------------------------------------- T2
def t2_coverage(c: Ctx):
    rows, wide = [], {}
    for g in GROUPS:
        f = c.share(c.m[g])
        wide[GROUP_LABELS[g]] = [round(f(b), 2) for b in c.cfg["bands_min"]]
        rows.append({"group": GROUP_LABELS[g], **_stats_row(c.m[g], c.w),
                     **{f"pct_within_{b}": round(f(b), 2) for b in (10, 15, 20, 30, 45, 60, 90, 120)}})
    save_table(c.state, "T2_coverage_by_band", pd.DataFrame(wide, index=pd.Index(c.cfg["bands_min"], name="minutes")),
               index=True)
    save_table(c.state, "T2_coverage_summary", pd.DataFrame(rows))
    f = c.share(c.m[c.main])
    c.key.update({f"main_pct_within_{b}": round(f(b), 1) for b in (15, 30, 60)})
    c.key["main_median_min"] = rows[GROUPS.index(c.main)]["median_min"]
    c.key["population"] = int(c.total)

    urban = c.b["urban"].to_numpy()
    rows = []
    for label, mask in [("Urban", urban), ("Rural", ~urban), ("All", np.ones_like(urban))]:
        w = c.w * mask
        for g in ("any_hospital", c.main):
            f = c.share(c.m[g], mask)
            rows.append({"area": label, "group": GROUP_LABELS[g], "residents": int(w.sum()),
                         **_stats_row(c.m[g], w), **{f"pct_within_{b}": round(f(b), 2) for b in (15, 30, 60)}})
    save_table(c.state, "T2b_coverage_urban_rural", pd.DataFrame(rows))
    c.key["rural_share_pct"] = round(100 * float(c.w[~urban].sum() / c.total), 1)


# ---------------------------------------------------------------- T3
def _acs_blocks(c: Ctx):
    if hasattr(c, "acs_b"):
        return c.acs_b
    acs = sources.acs_tracts(c.info["fips"], c.acfg["acs_year"]).set_index("tract")
    r = pd.DataFrame(index=acs.index)
    div = lambda a, b: (acs[a] / acs[b]).where(acs[b] > 0)  # noqa: E731
    r["age65"] = div("age65", "pop_total")
    r["below_poverty"] = div("below_poverty", "pov_universe")
    r["no_vehicle_household"] = div("hh_no_vehicle", "hh_total")
    r["uninsured"] = div("uninsured", "ins_universe")
    r["minority"] = 1 - div("nh_white", "race_universe")
    r["median_income"] = acs["median_income"]
    c.acs_tract = r
    c.acs_b = c.b[["tract"]].join(r, on="tract")
    return c.acs_b


def t3_equity(c: Ctx):
    a = _acs_blocks(c)
    m = c.m[c.main]
    urban = c.b["urban"].to_numpy()
    inc_q1 = a["median_income"] <= np.nanquantile(c.acs_tract["median_income"], 0.2)
    subgroups = {
        "All residents": np.ones(len(m)),
        "Urban residents": urban.astype(float),
        "Rural residents": (~urban).astype(float),
        "Age 65 and over": a["age65"].fillna(0).to_numpy(),
        "Below poverty line": a["below_poverty"].fillna(0).to_numpy(),
        "In households without a vehicle": a["no_vehicle_household"].fillna(0).to_numpy(),
        "Uninsured": a["uninsured"].fillna(0).to_numpy(),
        "Racial/ethnic minority": a["minority"].fillna(0).to_numpy(),
        "Lowest-income tracts (bottom 20%)": inc_q1.fillna(False).to_numpy().astype(float),
    }
    rows = []
    for name, frac in subgroups.items():
        w = c.w * frac
        if w.sum() == 0:
            continue
        rows.append({"subgroup": name, "people": int(round(w.sum())),
                     "pct_beyond_15": round(100 * float((w * (m > 15)).sum() / w.sum()), 2),
                     "pct_beyond_30": round(100 * float((w * (m > 30)).sum() / w.sum()), 2),
                     "pct_beyond_60": round(100 * float((w * (m > 60)).sum() / w.sum()), 2),
                     "median_min": round(weighted_quantile(m, w, 0.5), 1)})
    t = pd.DataFrame(rows)
    t.insert(0, "hospital_group", GROUP_LABELS[c.main])
    save_table(c.state, "T3_equity", t)
    c.key["equity"] = {r["subgroup"]: r["pct_beyond_30"] for r in rows}

    # tract level
    df = pd.DataFrame({"tract": c.b["tract"], "pop": c.w, "min": np.minimum(m, 121), "urban": urban})
    g = df.groupby("tract")
    tr = pd.DataFrame({"pop": g["pop"].sum(),
                       "mean_min": g.apply(lambda x: np.average(x["min"], weights=x["pop"]), include_groups=False),
                       "rural_share": g.apply(lambda x: 1 - np.average(x["urban"], weights=x["pop"]), include_groups=False)})
    tr = tr.join(c.acs_tract)
    if hasattr(c, "a_block"):
        tr["e2sfca_beds_per_1000"] = pd.Series(c.a_block, index=c.b.index).groupby(c.b["tract"]).apply(
            lambda s: np.average(s, weights=c.w[s.index]))
    save_table(c.state, "T3b_tract_access", tr.reset_index())

    # OLS: log(mean minutes) on tract covariates, population-weighted, HC1 standard errors
    X = tr[["rural_share", "age65", "below_poverty", "no_vehicle_household", "uninsured", "minority"]].copy()
    d = pd.concat([np.log(tr["mean_min"].clip(lower=1)).rename("y"), X, tr["pop"]], axis=1).dropna()
    if len(d) > 20:
        Xm = np.column_stack([np.ones(len(d)), d[X.columns].to_numpy()])
        W = d["pop"].to_numpy() / d["pop"].mean()
        sw = np.sqrt(W)
        beta, *_ = np.linalg.lstsq(Xm * sw[:, None], d["y"].to_numpy() * sw, rcond=None)
        resid = d["y"].to_numpy() - Xm @ beta
        XtWX_inv = np.linalg.inv((Xm * W[:, None]).T @ Xm)
        meat = (Xm * (W * resid)[:, None]).T @ (Xm * (W * resid)[:, None])
        n, k = Xm.shape
        V = XtWX_inv @ meat @ XtWX_inv * n / (n - k)
        se = np.sqrt(np.diag(V))
        reg = pd.DataFrame({"term": ["intercept"] + list(X.columns), "coef": beta, "se_hc1": se,
                            "t": beta / se, "pct_change_per_unit": 100 * (np.exp(beta) - 1)})
        reg["note"] = f"pop-weighted OLS of log(mean minutes to nearest {GROUP_LABELS[c.main]}); n={n} tracts"
        save_table(c.state, "T3c_tract_regression", reg.round(4))


# ---------------------------------------------------------------- T4
def _agree(df, a, b):
    d = df[b] - df[a]
    out = {"pairs": len(df), "mean_diff_min": d.mean(), "median_diff_min": d.median(), "mae_min": d.abs().mean(),
           "median_abs_pct_diff": (d.abs() / df[a].clip(lower=1)).median() * 100,
           "pearson_r": np.corrcoef(df[a], df[b])[0, 1], "pct_within_5_min": 100 * (d.abs() <= 5).mean()}
    for t in (30, 60):
        out[f"pct_agree_{t}min"] = 100 * ((df[a] <= t) == (df[b] <= t)).mean()
    return {k: round(float(v), 3) if not isinstance(v, int) else v for k, v in out.items()}


def t4_validation(c: Ctx):
    rows = []
    w = work_dir(c.state)
    p = w / "validation_engine.parquet"
    if p.exists():
        e = pd.read_parquet(p).dropna(subset=["our_minutes"])
        c.val_engine = e
        rows.append({"level": "engine: same tract points, our OSRM vs OpenTimes", **_agree(e, "opentimes_minutes", "our_minutes")})
        c.key["validation_engine"] = rows[-1]
    # product level: our hexagon-based time to the hospital vs OpenTimes tract-to-tract time
    try:
        ot = sources.opentimes(c.info["fips"])
        tc = sources.tract_centroids(c.info["fips"])
        h = c.hosp[c.hosp["in_state"]]
        d = haversine_km(h["lat"].to_numpy()[:, None], h["lon"].to_numpy()[:, None],
                         tc["lat"].to_numpy()[None, :], tc["lon"].to_numpy()[None, :])
        j = d.argmin(axis=1)
        hmap = pd.DataFrame({"facility_id": h["facility_id"].to_numpy(), "dest": tc["tract"].to_numpy()[j],
                             "km": d[np.arange(len(h)), j]})
        hmap = hmap[hmap["km"] <= 2.0]          # hospital within 2 km of its tract's population centre
        tc["cell"] = [h3.latlng_to_cell(a, o, c.cfg["h3_resolution"]) for a, o in zip(tc["lat"], tc["lon"])]
        ours = c.times.merge(hmap, on="facility_id").merge(tc[["tract", "cell"]].rename(columns={"tract": "origin"}),
                                                          on="cell")
        prod = ours.merge(ot, on=["origin", "dest"], suffixes=("_ours", "_ot"))
        prod = prod.rename(columns={"minutes_ours": "our_minutes", "minutes_ot": "opentimes_minutes"})
        if len(prod):
            c.val_product = prod
            rows.append({"level": "product: our hexagon-to-hospital time vs OpenTimes tract-to-tract",
                         **_agree(prod, "opentimes_minutes", "our_minutes")})
    except Exception as e:  # noqa: BLE001
        log.warning("product-level validation skipped: %s", e)
    if rows:
        save_table(c.state, "T4_validation", pd.DataFrame(rows))


# ---------------------------------------------------------------- T5
def t5_sensitivity(c: Ctx):
    m = c.m[c.main]
    urban = c.b["urban"].to_numpy()
    fin = m < INF
    variants = {
        "Baseline": m,
        f"Urban trips x {c.acfg['congestion_urban_factor']}": np.where(fin & urban, m * c.acfg["congestion_urban_factor"], m),
        f"All trips x {c.acfg['congestion_all_factor']}": np.where(fin, m * c.acfg["congestion_all_factor"], m),
    }
    in_only = c.ids[c.main] & c.ids["any_hospital_in_state_only"]
    variants["Without neighbouring-state hospitals"] = block_minutes(c.b, nearest_by_cell(c.times, in_only, c.instate))
    rows = []
    for name, mm in variants.items():
        f = c.share(mm)
        rows.append({"variant": name, "pct_within_15": round(f(15), 2), "pct_within_30": round(f(30), 2),
                     "pct_within_60": round(f(60), 2), "median_min": round(weighted_quantile(mm, c.w, 0.5), 1)})
    ag = work_dir(c.state) / "aggregation_check.parquet"
    if ag.exists():
        a = pd.read_parquet(ag).dropna()
        c.agg = a
        for col, label in (("block_minutes", "Origin = block point (vs res-8 hexagon)"),
                           ("res9_minutes", "Origin = res-9 hexagon (vs res-8 hexagon)")):
            d = a[col] - a["hex_minutes"]
            ww = a["pop"]
            rows.append({"variant": label, "pop_weighted_mean_diff_min": round(float(np.average(d, weights=ww)), 2),
                         "pop_weighted_mae_min": round(float(np.average(d.abs(), weights=ww)), 2),
                         "pct_within_2_min": round(100 * float(np.average(d.abs() <= 2, weights=ww)), 1),
                         "blocks": len(a)})
    no_road = c.w[c.b["cell"].isna().to_numpy()].sum()
    rows.append({"variant": "Residents without road access (counted as not covered)",
                 "people": int(no_road), "pct": round(100 * float(no_road / c.total), 3)})
    save_table(c.state, "T5_sensitivity", pd.DataFrame(rows))


# ---------------------------------------------------------------- T6
def t6_closures(c: Ctx):
    w = work_dir(c.state)
    p = w / "closed_hospitals.csv"
    if not p.exists():
        log.warning("closures skipped: run analysis.route_checks first")
        return
    cl = pd.read_csv(p, dtype={"facility_id": str})
    for k in ("same_site_as_current", "in_reach"):
        cl[k] = cl[k].astype(str).str.lower().isin(["true", "1"])
    cl["term_date"] = pd.to_datetime(cl["term_date"])
    # manual review (config/closures_review.csv): a CMS termination is not always a closure
    from .route_checks import load_review
    rv = load_review()
    rv = rv.rename(columns={"name": "review_name"})
    cl = cl.merge(rv[[k for k in ("facility_id", "decision", "include", "ed_retained", "end_date", "note", "source")
                      if k in rv]], on="facility_id", how="left")
    cand = ~cl["same_site_as_current"] & cl["in_reach"]
    cl.loc[cl["same_site_as_current"], "decision"] = cl.loc[cl["same_site_as_current"], "decision"].fillna("same_site_ccn_change")
    cl.loc[~cl["in_reach"], "decision"] = cl.loc[~cl["in_reach"], "decision"].fillna("out_of_reach")
    unrev = cand & cl["decision"].isna()
    if unrev.any():
        log.warning("closures: %s terminated hospitals in reach have no review; counted as closures: %s",
                    int(unrev.sum()), ", ".join(cl.loc[unrev, "facility_id"]))
    cl.loc[unrev, "decision"] = "unreviewed"
    cl["include"] = pd.to_numeric(cl.get("include"), errors="coerce")
    cl.loc[unrev, "include"] = 1
    cl["used_as_closure"] = cand & (cl["include"] == 1)
    save_table(c.state, "T6_closed_hospitals", cl[["facility_id", "name", "city", "state", "category", "term_date",
                                                     "beds_certified", "same_site_as_current", "m_to_current_hospital",
                                                     "in_reach", "km_to_state", "decision", "used_as_closure",
                                                     "note", "source"]].sort_values("term_date"))
    rvt = cl[cand].groupby("decision").size().rename("hospitals").reset_index()
    save_table(c.state, "T6d_closure_review_summary", rvt)
    ht = pd.read_parquet(w / "hist_times.parquet")
    base = pd.Timestamp(c.acfg["baseline_date"])
    pos = c.pos()
    closed = cl[cl["used_as_closure"]]
    c.closure_ids = set(closed["facility_id"])
    missing = set(closed["facility_id"]) - set(ht["facility_id"].astype(str))
    if missing:
        log.warning("closures: no routed times for %s (rerun route_checks --only closures)", ", ".join(sorted(missing)))
    # current hospitals that opened after the baseline (not at the site of a closed record = new hospital)
    cur = c.hosp[c.hosp["facility_id"].isin(c.ids["general_acute_incl_cah"])]
    start = pos.set_index("ccn")["start_date"]
    opened = cur[cur["facility_id"].map(start) > base]
    if len(opened) and len(cl):
        same = cl[cl["same_site_as_current"]]
        dd = [haversine_km(r.lat, r.lon, same["lat"].to_numpy(), same["lon"].to_numpy()).min() * 1000 if len(same) else 1e9
              for r in opened.itertuples()]
        opened = opened[np.array(dd) > c.acfg["same_site_m"]]
    save_table(c.state, "T6c_opened_hospitals", opened[["facility_id", "name", "city", "state", "category"]])
    now_ids = c.ids[c.main]
    then_ids = (now_ids - set(opened["facility_id"]))
    t_then = pd.concat([c.times[c.times["facility_id"].isin(then_ids)], ht[ht["facility_id"].isin(set(closed["facility_id"]))]])
    m_then = block_minutes(c.b, t_then[t_then["cell"].isin(c.instate)].groupby("cell")["minutes"].min())
    m_now = c.m[c.main]
    c.m_then = m_then
    rows = []
    for label, mm in ((f"{base.year} (baseline)", m_then), ("Now", m_now)):
        f = c.share(mm)
        rows.append({"hospitals": label, "pct_within_15": round(f(15), 2), "pct_within_30": round(f(30), 2),
                     "pct_within_60": round(f(60), 2), "median_min": round(weighted_quantile(mm, c.w, 0.5), 1)})
    diff = np.where((m_now < INF) & (m_then < INF), m_now - m_then, np.where(m_now >= INF, 120, 0))
    rows.append({"hospitals": "Change", "residents_time_up_5plus_min": int(c.w[diff > 5].sum()),
                 "residents_time_up_10plus_min": int(c.w[diff > 10].sum()),
                 "residents_lost_30min_access": int(c.w[(m_then <= 30) & (m_now > 30)].sum()),
                 "residents_gained_30min_access": int(c.w[(m_then > 30) & (m_now <= 30)].sum()),
                 "closed_hospitals_used": len(closed), "opened_hospitals_removed": len(opened)})
    save_table(c.state, "T6b_access_then_vs_now", pd.DataFrame(rows))
    c.key["closures"] = {"closed_hospitals": len(closed), "opened": len(opened),
                         "review": dict(zip(rvt["decision"], rvt["hospitals"].astype(int))),
                         "closed_without_times": sorted(missing),
                         "residents_lost_30min_access": rows[-1]["residents_lost_30min_access"]}


# ---------------------------------------------------------------- T7
def t7_competition(c: Ctx):
    rows = []
    bins = [(0, 0, "0"), (1, 1, "1"), (2, 2, "2"), (3, 4, "3-4"), (5, 9, "5-9"), (10, 19, "10-19"), (20, 10**6, "20+")]
    for band in (15, 30, 60):
        n = c.b["cell"].map(count_within(c.times, c.ids[c.main], band, c.instate)).fillna(0).to_numpy()
        row = {"minutes": band}
        for lo, hi, lab in bins:
            row[f"pct_residents_{lab}"] = round(100 * float(c.w[(n >= lo) & (n <= hi)].sum() / c.total), 2)
        row["pop_weighted_mean_hospitals"] = round(float(np.average(n, weights=c.w)), 2)
        rows.append(row)
        if band == 30:
            c.n30 = n
    save_table(c.state, "T7_competition_residents", pd.DataFrame(rows))

    # hospital level (30 min): residents served and their average number of choices
    pop_cell = pd.Series(c.w, index=c.b.index).groupby(c.b["cell"]).sum()
    t = c.times[c.times["facility_id"].isin(c.ids[c.main]) & c.times["cell"].isin(c.instate) & (c.times["minutes"] <= 30)]
    nc = t.groupby("cell").size()
    t = t.assign(pop=t["cell"].map(pop_cell).fillna(0), n=t["cell"].map(nc))
    hl = t.groupby("facility_id").apply(lambda g: pd.Series({
        "residents_within_30": int(g["pop"].sum()),
        "mean_hospitals_reachable_popw": round(float(np.average(g["n"], weights=g["pop"])) if g["pop"].sum() else np.nan, 2),
        "residents_with_no_alternative": int(g.loc[g["n"] == 1, "pop"].sum())}), include_groups=False)
    hl = c.hosp.set_index("facility_id")[["name", "city", "state", "category", "in_state"]].join(hl, how="inner")
    save_table(c.state, "T7b_hospital_competition_30min", hl.reset_index().sort_values("residents_with_no_alternative",
                                                                                         ascending=False))


# ---------------------------------------------------------------- T8
def t8_2sfca(c: Ctx):
    if not hasattr(c, "hosp_beds"):
        t1_hospitals(c)
    wts = {int(k): float(v) for k, v in c.acfg["e2sfca_weights"].items()}
    d0 = c.acfg["e2sfca_catchment_min"]
    sup_ids = c.ids["general_acute_incl_cah"] & c.ids["any_hospital_in_state_only"]
    beds = pd.to_numeric(c.hosp_beds.reindex(list(sup_ids)), errors="coerce").dropna()
    beds = beds[beds > 0]
    if beds.empty:
        raise RuntimeError("no bed counts (Provider of Services file not available); 2SFCA needs beds")
    # demand: in-state residents + residents of neighbouring states in hexagons near the border
    pop_cell = pd.Series(c.w, index=c.b.index).groupby(c.b["cell"]).sum()
    res = c.cfg["h3_resolution"]
    for f in c.acfg.get("neighbor_population_fips", []):
        try:
            nb = sources.census_blocks(f)
            cells = pd.Series([h3.latlng_to_cell(a, o, res) for a, o in zip(nb["lat"], nb["lon"])])
            pop_cell = pop_cell.add(nb["pop"].groupby(cells.to_numpy()).sum(), fill_value=0)
        except Exception as e:  # noqa: BLE001
            log.warning("neighbour population %s skipped: %s", f, e)
    t = c.times[c.times["facility_id"].isin(set(beds.index)) & (c.times["minutes"] <= d0)].copy()
    edges = sorted(wts)
    t["w"] = pd.cut(t["minutes"], [0] + edges, labels=[wts[e] for e in edges], include_lowest=True).astype(float)
    t["pop"] = pd.to_numeric(t["cell"].map(pop_cell), errors="coerce").fillna(0).astype(float)
    demand = (t["pop"] * t["w"]).groupby(t["facility_id"]).sum()
    ratio = (beds / demand).replace([np.inf], np.nan).fillna(0)
    t["r"] = t["facility_id"].map(ratio) * t["w"]
    acc = t.groupby("cell")["r"].sum() * 1000
    c.a_block = c.b["cell"].map(acc).fillna(0).to_numpy()
    urban = c.b["urban"].to_numpy()
    rows = []
    for label, mask in (("All", np.ones(len(urban), bool)), ("Urban", urban), ("Rural", ~urban)):
        w = c.w * mask
        rows.append({"area": label, "residents": int(w.sum()),
                     "mean_beds_per_1000": round(float(np.average(c.a_block, weights=w)), 3),
                     "median_beds_per_1000": round(weighted_quantile(c.a_block, w, 0.5), 3),
                     "pct_residents_zero_access": round(100 * float(w[c.a_block == 0].sum() / w.sum()), 2)})
    t8 = pd.DataFrame(rows)
    t8["note"] = (f"E2SFCA, catchment {d0} min, weights {wts}; supply = beds of in-state general acute and critical "
                  "access hospitals (CMS Provider of Services); demand includes neighbouring-state residents")
    save_table(c.state, "T8_capacity_2sfca", t8)
    c.acc_cell = acc


# ---------------------------------------------------------------- T9
def t9_counties(c: Ctx):
    _, counties = sources.boundaries()
    names = counties.assign(county=counties["STATEFP"] + counties["COUNTYFP"]).set_index("county")["NAME"]
    m = c.m[c.main]
    df = pd.DataFrame({"county": c.b["county"], "pop": c.w, "m": m, "urban": c.b["urban"]})
    if hasattr(c, "a_block"):
        df["acc"] = c.a_block
    g = df.groupby("county")
    out = pd.DataFrame({
        "name": names.reindex(g.size().index),
        "residents": g["pop"].sum().astype(int),
        "median_min": g.apply(lambda x: weighted_quantile(x["m"].to_numpy(), x["pop"].to_numpy(), 0.5), include_groups=False).round(1),
        "pct_beyond_30": g.apply(lambda x: 100 * np.average(x["m"] > 30, weights=x["pop"]), include_groups=False).round(2),
        "pct_beyond_60": g.apply(lambda x: 100 * np.average(x["m"] > 60, weights=x["pop"]), include_groups=False).round(2),
        "pct_urban": g.apply(lambda x: 100 * np.average(x["urban"], weights=x["pop"]), include_groups=False).round(1),
    })
    if "acc" in df:
        out["mean_beds_per_1000_e2sfca"] = g.apply(lambda x: np.average(x["acc"], weights=x["pop"]), include_groups=False).round(3)
    save_table(c.state, "T9_counties", out.reset_index().sort_values("pct_beyond_30", ascending=False))


def write_summary(c: Ctx):
    p = results_dir(c.state) / "summary.md"
    k = c.key
    lines = [f"# Key numbers: {c.info['name']} (data version {c.cfg['version']})", "",
             f"- Residents (2020 Census): {k.get('population', 0):,}",
             f"- Hospitals: {k.get('hospitals_in_state')} in state, {k.get('border_hospitals')} in neighbouring states used as destinations",
             f"- Main hospital group: {GROUP_LABELS[c.main]}",
             f"- Within 15 / 30 / 60 min: {k.get('main_pct_within_15')}% / {k.get('main_pct_within_30')}% / {k.get('main_pct_within_60')}%",
             f"- Median drive time to the nearest one: {k.get('main_median_min')} min",
             f"- Residents in rural areas: {k.get('rural_share_pct')}%"]
    if "equity" in k:
        lines += ["", "## Share beyond 30 minutes, by subgroup"] + [f"- {s}: {v}%" for s, v in k["equity"].items()]
    if "validation_engine" in k:
        v = k["validation_engine"]
        lines += ["", "## Validation against OpenTimes (engine level)",
                  f"- {v['pairs']} pairs; median difference {v['median_diff_min']} min; "
                  f"{v['pct_within_5_min']}% within 5 min; agreement at 30 min {v['pct_agree_30min']}%; r = {v['pearson_r']}"]
    if "closures" in k:
        cl = k["closures"]
        lines += ["", "## Closures since the baseline",
                  f"- Terminated hospitals in reach, by review decision: "
                  + ", ".join(f"{k} {v}" for k, v in cl.get("review", {}).items()),
                  f"- {cl['closed_hospitals']} confirmed closures used; {cl['opened']} hospitals opened since",
                  f"- Residents who lost access within 30 min: {cl['residents_lost_30min_access']:,}"]
    p.write_text("\n".join(lines) + "\n")
    (results_dir(c.state) / "key_numbers.json").write_text(json.dumps(k, indent=2, default=str))


def run(state: str) -> Ctx:
    # failure notes from an earlier run must not linger next to tables that now exist
    for sub in ("tables", "figures"):
        for f in (results_dir(state) / sub).glob("FAILED_*.txt"):
            f.unlink()
    for f in work_dir(state).glob("FAILED_*.txt"):
        f.unlink()
    c = Ctx(state)
    for step in (t1_hospitals, t2_coverage, t8_2sfca, t3_equity, t4_validation, t5_sensitivity, t6_closures,
                 t7_competition, t9_counties):
        try:
            step(c)
        except Exception as e:  # noqa: BLE001  one table failing must not stop the others
            log.error("%s failed: %s", step.__name__, e)
            (results_dir(state) / "tables" / f"FAILED_{step.__name__}.txt").write_text(traceback.format_exc())
    write_summary(c)
    return c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="michigan")
    run(ap.parse_args().state)


if __name__ == "__main__":
    main()
