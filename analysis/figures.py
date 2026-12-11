"""Publication figures (results/<state>/figures/*.png at 300 dpi and *.pdf).

F1 study area and hospitals            F5 equity: share beyond 30 min by subgroup
F2 drive time to the nearest hospital  F6 capacity-adjusted accessibility (E2SFCA)
F3 overlap: hospitals within 30 min    F7 closures: change in drive time since the baseline
F4 coverage curves by hospital group   F8 validation against OpenTimes;  F9 aggregation check

Maps: equal-area projection, scale bar in km, north arrow, Viridis colours, Census boundaries.
Run after analysis.stats (it reuses the same computations).

Usage: python -m analysis.figures --state michigan
"""
from __future__ import annotations

import argparse
import traceback

import geopandas as gpd
import h3
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import BoundaryNorm, ListedColormap  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

from pipeline.common import log  # noqa: E402

from . import sources  # noqa: E402
from .common import GROUP_LABELS, INF, results_dir  # noqa: E402
from .stats import Ctx, t1_hospitals, t3_equity, t4_validation, t5_sensitivity, t6_closures, t8_2sfca  # noqa: E402

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.titlesize": 10,
                     "axes.spines.top": False, "axes.spines.right": False})
VIRIDIS6 = ["#FDE725", "#7AD151", "#22A884", "#2A788E", "#414487", "#440154"]
GREY = "#d9d9d9"


def save(c: Ctx, fig, name: str):
    d = results_dir(c.state) / "figures"
    fig.savefig(d / f"{name}.png", dpi=300, bbox_inches="tight")
    fig.savefig(d / f"{name}.pdf", bbox_inches="tight")
    plt.close(fig)
    log.info("figure %s", name)


# ---------------------------------------------------------------- map helpers
def base_map(c: Ctx, ax, neighbours=True):
    crs = c.acfg["map_crs"]
    st, co = sources.boundaries()
    st = st.to_crs(crs)
    me = st[st["STUSPS"] == c.info["usps"]]
    xmin, ymin, xmax, ymax = me.total_bounds
    pad = 0.04 * max(xmax - xmin, ymax - ymin)
    if neighbours:
        st.plot(ax=ax, color="#f2f2f2", edgecolor="#9e9e9e", linewidth=0.4, zorder=0)
    me.plot(ax=ax, color="white", edgecolor="#4d4d4d", linewidth=0.6, zorder=1)
    co[co["STATEFP"] == c.info["fips"]].to_crs(crs).boundary.plot(ax=ax, color="#bdbdbd", linewidth=0.2, zorder=3)
    ax.set_xlim(xmin - pad, xmax + pad)
    ax.set_ylim(ymin - pad, ymax + pad)
    ax.set_axis_off()
    scale_bar(ax)
    north_arrow(ax)
    return crs


def scale_bar(ax):
    """Black-and-white scale bar (km), about a fifth of the map width, bottom left."""
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    target = 0.2 * (x1 - x0) / 1000
    km = min([5, 10, 20, 25, 50, 100, 200, 250, 500], key=lambda k: abs(k - target))
    x, y = x0 + 0.04 * (x1 - x0), y0 + 0.04 * (y1 - y0)
    L, h = km * 1000, 0.012 * (y1 - y0)
    ax.add_patch(plt.Rectangle((x, y), L / 2, h, facecolor="black", edgecolor="black", lw=0.6, zorder=10))
    ax.add_patch(plt.Rectangle((x + L / 2, y), L / 2, h, facecolor="white", edgecolor="black", lw=0.6, zorder=10))
    for frac, lab in ((0, "0"), (0.5, f"{km / 2:g}"), (1, f"{km} km")):
        ax.text(x + frac * L, y + 1.6 * h, lab, ha="center", va="bottom", fontsize=7, zorder=10)


def north_arrow(ax):
    """North arrow, top left."""
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    x, y = x0 + 0.05 * (x1 - x0), y1 - 0.14 * (y1 - y0)
    ax.annotate("N", xy=(x, y + 0.08 * (y1 - y0)), xytext=(x, y), ha="center", va="center", fontsize=9,
                fontweight="bold", arrowprops=dict(arrowstyle="-|>", color="black", lw=1.2), zorder=10)


def hexes(values: pd.Series, crs: str) -> gpd.GeoDataFrame:
    """GeoDataFrame of H3 hexagons (index = cell id) with a 'v' column, projected."""
    polys = [Polygon([(lo, la) for la, lo in h3.cell_to_boundary(cid)]) for cid in values.index]
    return gpd.GeoDataFrame({"v": values.to_numpy()}, geometry=polys, crs="EPSG:4326").to_crs(crs)


def by_res7(c: Ctx, block_values: np.ndarray, how="median") -> pd.Series:
    """Population-weighted summary of block values on resolution-7 hexagons (~5 km2)."""
    p7 = np.array([h3.cell_to_parent(h, 7) for h in c.b["hex"]])
    df = pd.DataFrame({"p": p7, "v": np.asarray(block_values, float), "w": c.w})
    if how == "mean":
        df["vw"] = df["v"] * df["w"]
        g = df.groupby("p")
        return (g["vw"].sum() / g["w"].sum().replace(0, np.nan)).fillna(df.groupby("p")["v"].mean())
    df = df.sort_values(["p", "v"])
    df["cw"] = df.groupby("p")["w"].cumsum()
    half = df.groupby("p")["w"].transform("sum") / 2
    return df[df["cw"] >= half].groupby("p")["v"].first()


def class_map(c: Ctx, ax, values: pd.Series, bounds, colors, labels, title, legend_title):
    crs = base_map(c, ax)
    g = hexes(values, crs)
    cmap = ListedColormap(colors)
    norm = BoundaryNorm(bounds, cmap.N)
    g.plot(ax=ax, column="v", cmap=cmap, norm=norm, linewidth=0, zorder=2)
    ax.legend(handles=[Patch(facecolor=col, label=lab) for col, lab in zip(colors, labels)],
              title=legend_title, loc="center left", bbox_to_anchor=(1.0, 0.5), frameon=False, fontsize=7.5,
              title_fontsize=8, alignment="left")
    ax.set_title(title, loc="left")
    return crs


# ---------------------------------------------------------------- figures
def f1_study_area(c: Ctx):
    fig, ax = plt.subplots(figsize=(7.5, 6.5))
    crs = base_map(c, ax)
    h = c.hosp
    pts = gpd.GeoDataFrame(h, geometry=gpd.points_from_xy(h["lon"], h["lat"]), crs="EPSG:4326").to_crs(crs)
    style = {"general_acute": ("o", "#2A788E", 16), "critical_access": ("^", "#22A884", 22),
             "psychiatric": ("s", "#414487", 12), "childrens": ("D", "#7AD151", 14)}
    for cat, (mk, col, sz) in style.items():
        s = pts[(pts["category"] == cat) & pts["in_state"]]
        ax.scatter(s.geometry.x, s.geometry.y, marker=mk, s=sz, color=col, edgecolor="white", linewidth=0.4, zorder=5)
    o = pts[~pts["category"].isin(style) & pts["in_state"]]
    ax.scatter(o.geometry.x, o.geometry.y, marker="s", s=10, color="#7f7f7f", edgecolor="white", linewidth=0.3, zorder=5)
    b = pts[~pts["in_state"]]
    ax.scatter(b.geometry.x, b.geometry.y, marker="o", s=12, facecolor="white", edgecolor="#4d4d4d", linewidth=0.6, zorder=4)
    labels = {"general_acute": "General acute", "critical_access": "Critical access", "psychiatric": "Psychiatric",
              "childrens": "Children's"}
    handles = [Line2D([], [], marker=mk, ls="", color=col, markeredgecolor="white", markersize=6, label=labels[cat])
               for cat, (mk, col, _) in style.items()]
    handles += [Line2D([], [], marker="s", ls="", color="#7f7f7f", markersize=5, label="Other (federal, long-term)"),
                Line2D([], [], marker="o", ls="", markerfacecolor="white", markeredgecolor="#4d4d4d", markersize=5,
                       label="Neighbouring-state hospital (destination only)")]
    ax.legend(handles=handles, loc="center left", bbox_to_anchor=(1.0, 0.5), frameon=False, fontsize=7.5)
    ax.set_title(f"Hospitals in {c.info['name']} and neighbouring states within reach", loc="left")
    save(c, fig, "F1_study_area")


def f2_nearest_time(c: Ctx):
    m = np.where(c.m[c.main] >= INF, 200, c.m[c.main])
    v = by_res7(c, m)
    bounds = [0, 10, 20, 30, 45, 60, 90, 1000]
    colors = ["#FDE725", "#A0DA39", "#4AC16D", "#1FA187", "#277F8E", "#365C8D", "#46327E"]
    labels = ["≤ 10", "10–20", "20–30", "30–45", "45–60", "60–90", "> 90 or none"]
    fig, ax = plt.subplots(figsize=(7.5, 6.5))
    class_map(c, ax, v, bounds, colors, labels,
              f"Drive time to the nearest {GROUP_LABELS[c.main].lower()}", "Minutes (population-weighted median)")
    save(c, fig, "F2_drive_time_nearest")


def f3_overlap(c: Ctx):
    if not hasattr(c, "n30"):
        from .stats import t7_competition
        t7_competition(c)
    v = by_res7(c, c.n30)
    bounds = [-0.5, 0.5, 1.5, 2.5, 4.5, 9.5, 19.5, 1e6]
    colors = [GREY] + VIRIDIS6
    labels = ["0", "1", "2", "3–4", "5–9", "10–19", "20+"]
    fig, ax = plt.subplots(figsize=(7.5, 6.5))
    class_map(c, ax, v, bounds, colors, labels, "Hospitals reachable within 30 minutes (overlap of service areas)",
              f"Number of {GROUP_LABELS[c.main].lower()}s")
    save(c, fig, "F3_overlap_30min")


def f4_coverage_curves(c: Ctx):
    fig, ax = plt.subplots(figsize=(6, 3.8))
    x = np.arange(0, 121)
    styles = {"any_hospital": ("#2A788E", "-"), "general_acute_incl_cah": ("#22A884", "--"),
              "general_acute_with_er": ("#440154", "-"), "any_hospital_in_state_only": ("#7f7f7f", ":")}
    for g, (col, ls) in styles.items():
        m = c.m[g]
        y = [100 * c.w[m <= t].sum() / c.total for t in x]
        ax.plot(x, y, color=col, ls=ls, lw=2, label=GROUP_LABELS[g])
    ax.set_xlabel("One-way drive time (minutes)")
    ax.set_ylabel("Residents within the time (%)")
    ax.set_xlim(0, 120)
    ax.set_ylim(0, 100)
    ax.set_xticks(range(0, 121, 10))
    ax.grid(axis="y", color="#e7e7e7", lw=0.8)
    ax.legend(frameon=False, fontsize=7.5, loc="lower right")
    ax.set_title(f"Share of {c.info['name']} residents within each drive time of the nearest hospital", loc="left")
    save(c, fig, "F4_coverage_curves")


def f5_equity(c: Ctx):
    p = results_dir(c.state) / "tables" / "T3_equity.csv"
    if not p.exists():
        t3_equity(c)
    t = pd.read_csv(p).iloc[::-1]
    fig, ax = plt.subplots(figsize=(6, 3.8))
    y = np.arange(len(t))
    ax.barh(y, t["pct_beyond_30"], color="#2A788E", height=0.6)
    allv = t.loc[t["subgroup"] == "All residents", "pct_beyond_30"]
    if len(allv):
        ax.axvline(allv.iloc[0], color="#4d4d4d", ls=(0, (6, 4)), lw=1.2)
    for yy, v in zip(y, t["pct_beyond_30"]):
        ax.text(v + 0.3, yy, f"{v:.1f}%", va="center", fontsize=7.5)
    ax.set_yticks(y, t["subgroup"])
    ax.set_xlabel("Living more than 30 minutes from the nearest hospital (%)")
    ax.set_title(f"Who lives beyond 30 minutes? ({GROUP_LABELS[c.main].lower()})", loc="left")
    save(c, fig, "F5_equity_beyond_30min")


def f6_2sfca(c: Ctx):
    if not hasattr(c, "a_block"):
        t1_hospitals(c)
        t8_2sfca(c)
    v = by_res7(c, c.a_block, "mean")
    q = np.nanquantile(v[v > 0], [0.2, 0.4, 0.6, 0.8]) if (v > 0).any() else [1, 2, 3, 4]
    bounds = [-1e-9, 1e-9] + list(q) + [1e9]
    colors = [GREY, "#FDE725", "#7AD151", "#22A884", "#2A788E", "#440154"]
    labels = ["0 (no hospital within 30 min)"] + [f"{a:.2f}–{b:.2f}" for a, b in zip([0] + list(q[:-1]), q)] + [f"> {q[-1]:.2f}"]
    fig, ax = plt.subplots(figsize=(7.5, 6.5))
    class_map(c, ax, v, bounds, colors, labels, "Capacity-adjusted access (enhanced two-step floating catchment)",
              "Hospital beds per 1,000 residents")
    save(c, fig, "F6_capacity_2sfca")


def f7_closures(c: Ctx):
    if not hasattr(c, "m_then"):
        t6_closures(c)
    if not hasattr(c, "m_then"):
        return
    now = np.where(c.m[c.main] >= INF, 121, c.m[c.main])
    then = np.where(c.m_then >= INF, 121, c.m_then)
    v = by_res7(c, np.clip(now - then, 0, None), "mean")
    bounds = [-0.01, 0.5, 5, 10, 20, 1e6]
    colors = [GREY, "#FDE725", "#22A884", "#2A788E", "#440154"]
    labels = ["no change", "0.5–5", "5–10", "10–20", "> 20"]
    fig, ax = plt.subplots(figsize=(7.5, 6.5))
    crs = class_map(c, ax, v, bounds, colors, labels, f"Increase in drive time since {c.acfg['baseline_date'][:4]}",
                    "Minutes added")
    from .common import work_dir
    cl = pd.read_csv(work_dir(c.state) / "closed_hospitals.csv")
    cl = cl[cl["lat"].notna() & ~cl["same_site_as_current"].astype(str).str.lower().isin(["true", "1"])]
    used = getattr(c, "closure_ids", None)
    if used is not None:
        cl = cl[cl["facility_id"].astype(str).isin(used)]
    if len(cl):
        p = gpd.GeoSeries(gpd.points_from_xy(cl["lon"], cl["lat"]), crs="EPSG:4326").to_crs(crs)
        ax.scatter(p.x, p.y, marker="x", s=28, color="#d62728", lw=1.4, zorder=6, label="Closed hospital")
    save(c, fig, "F7_closures_change")


def f8_validation(c: Ctx):
    if not hasattr(c, "val_engine") and not hasattr(c, "val_product"):
        t4_validation(c)
    sets = [(k, getattr(c, k)) for k in ("val_engine", "val_product") if hasattr(c, k)]
    if not sets:
        return
    fig, axes = plt.subplots(1, len(sets), figsize=(3.4 * len(sets), 3.4), squeeze=False)
    titles = {"val_engine": "Same points (engine)", "val_product": "Hexagon to hospital (product)"}
    for ax, (k, d) in zip(axes[0], sets):
        ax.hexbin(d["opentimes_minutes"], d["our_minutes"], gridsize=40, cmap="viridis", mincnt=1, linewidths=0)
        ax.plot([0, 120], [0, 120], color="#4d4d4d", ls=(0, (6, 4)), lw=1)
        ax.set_xlim(0, 120)
        ax.set_ylim(0, 130)
        ax.set_xlabel("OpenTimes (minutes)")
        ax.set_ylabel("This study (minutes)")
        r = np.corrcoef(d["opentimes_minutes"], d["our_minutes"])[0, 1]
        ax.set_title(f"{titles[k]}\nn = {len(d):,}, r = {r:.3f}", loc="left")
    save(c, fig, "F8_validation_opentimes")


def f9_aggregation(c: Ctx):
    if not hasattr(c, "agg"):
        t5_sensitivity(c)
    if not hasattr(c, "agg"):
        return
    a = c.agg
    fig, ax = plt.subplots(figsize=(5, 3.2))
    bins = np.arange(-10, 10.5, 0.5)
    ax.hist(np.clip(a["block_minutes"] - a["hex_minutes"], -10, 10), bins=bins, weights=a["pop"],
            color="#2A788E", alpha=0.9, label="Block point")
    ax.hist(np.clip(a["res9_minutes"] - a["hex_minutes"], -10, 10), bins=bins, weights=a["pop"],
            histtype="step", color="#440154", lw=1.6, label="Resolution-9 hexagon")
    ax.set_xlabel("Difference from the resolution-8 hexagon (minutes)")
    ax.set_ylabel("Residents (sample, weighted)")
    ax.legend(frameon=False, fontsize=7.5)
    ax.set_title("Effect of the origin point on drive time", loc="left")
    save(c, fig, "F9_aggregation_check")


def main(c: Ctx | None = None, state: str = "michigan"):
    c = c or Ctx(state)
    for f in (f1_study_area, f2_nearest_time, f3_overlap, f4_coverage_curves, f5_equity, f6_2sfca, f7_closures,
              f8_validation, f9_aggregation):
        try:
            f(c)
        except Exception as e:  # noqa: BLE001
            log.error("%s failed: %s", f.__name__, e)
            (results_dir(c.state) / "figures" / f"FAILED_{f.__name__}.txt").write_text(traceback.format_exc())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="michigan")
    main(state=ap.parse_args().state)
