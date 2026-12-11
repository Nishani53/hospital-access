/* Hospital Access – browser app. No server: everything is read from static files in data/. */
(() => {
  "use strict";

  const BANDS = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120];

  // Drive time to the nearest hospital: one-hue blue ramp (light = short, dark = long)
  const BLUE = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced",
                "#338ced", "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96"];
  const blueExpr = (prop) => ["step", ["get", prop], BLUE[0],
    ...BANDS.slice(0, -1).flatMap((b, k) => [b + 0.0001, BLUE[k + 1]])];

  // Overlap: number of hospitals reachable within the chosen time. Viridis colour scale
  // (perceptually uniform, colour-blind safe, prints in greyscale): yellow = 1 hospital,
  // dark purple = 20 or more.
  const OVERLAP = [
    { from: 1, label: "1", color: "#FDE725" },
    { from: 2, label: "2", color: "#7AD151" },
    { from: 3, label: "3–4", color: "#22A884" },
    { from: 5, label: "5–9", color: "#2A788E" },
    { from: 10, label: "10–19", color: "#414487" },
    { from: 20, label: "20+", color: "#440154" },
  ];
  const INCOMPLETE = "#b8bcc4";
  // Outline colours for selected hospitals (fixed order, never cycled; max 8)
  const SEL_COLORS = ["#257de0", "#00b894", "#6a4ce2", "#ee7fac", "#008a17", "#f2a600", "#ec4647", "#37474f"];
  const SEL_FILL = "#2A788E";   // same light fill for every selected area: overlaps add up and get darker
  const MAX_SEL = SEL_COLORS.length;

  const S = {
    status: null, hospitals: [], byId: new Map(),
    mode: "near", view: "overlap", t: 30, point: null, entry: null,
    sel: [], focus: null, areas: new Map(),
    res: 8, lres: 4, shards: new Map(), marker: null, overlapLoaded: false,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (n) => (n == null ? "–" : Number(n).toLocaleString("en-US"));
  const bandIndex = (t) => BANDS.indexOf(t);

  // ---------- map ----------
  const map = new maplibregl.Map({
    container: "map",
    style: "https://tiles.openfreemap.org/styles/positron",
    center: [-85.4, 44.6], zoom: 5.7, maxZoom: 16, minZoom: 3,
    attributionControl: { compact: false, customAttribution:
      'Hospitals: <a href="https://data.cms.gov/provider-data/dataset/xubh-q36u">CMS</a> · Population: U.S. Census 2020 · Travel times: OSRM on <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · Basemap: <a href="https://openfreemap.org">OpenFreeMap</a>' },
  });
  // If the free basemap is unavailable, fall back to a plain background so the data still shows.
  let styleFallback = false;
  map.on("error", (e) => {
    if (!styleFallback && !map.isStyleLoaded() && !map.getSource("hosp")) {
      styleFallback = true;
      console.warn("Basemap unavailable, using plain background", e.error);
      map.setStyle({ version: 8, glyphs: "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf", sources: {},
        layers: [{ id: "bg", type: "background", paint: { "background-color": "#eef1f4" } }] });
    }
  });
  map.addControl(new maplibregl.NavigationControl(), "top-right");
  // Metric scale (SI, as in the publications), with miles underneath for US readers
  // (in this corner the control added last sits on top, so miles are added first)
  map.addControl(new maplibregl.ScaleControl({ unit: "imperial", maxWidth: 120 }), "bottom-right");
  map.addControl(new maplibregl.ScaleControl({ unit: "metric", maxWidth: 120 }), "bottom-right");

  async function getJSON(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${r.status} ${url}`);
    return r.json();
  }

  async function init() {
    [S.status, S.hospitals] = await Promise.all([getJSON("data/status.json"), getJSON("data/hospitals.json")]);
    S.res = S.status.h3_resolution || 8;
    S.lres = S.status.lookup_parent_res || 4;
    S.hospitals.forEach((h) => S.byId.set(h.id, h));
    renderStatus();
    fillTypeFilter();
    fillHospitalSearch();
    renderAccessLegend();
    await new Promise((ok) => (map.loaded() ? ok() : map.on("load", ok)));
    addLayers();
    readHash();
  }

  function addLayers() {
    const empty = { type: "FeatureCollection", features: [] };

    map.addSource("access", { type: "geojson", data: "data/access.geojson" });
    map.addLayer({ id: "access-fill", type: "fill", source: "access", layout: { visibility: "none" },
      paint: { "fill-color": blueExpr("t"), "fill-opacity": 0.65 } });

    map.addSource("overlap", { type: "geojson", data: empty });
    map.addLayer({ id: "overlap-fill", type: "fill", source: "overlap", layout: { visibility: "none" },
      paint: { "fill-color": "#000", "fill-opacity": 0.7 } });

    map.addSource("sel", { type: "geojson", data: empty });
    map.addLayer({ id: "sel-fill", type: "fill", source: "sel",
      paint: { "fill-color": SEL_FILL, "fill-opacity": 0.35 } });
    map.addLayer({ id: "sel-line", type: "line", source: "sel",
      paint: { "line-color": ["get", "col"], "line-width": ["interpolate", ["linear"], ["zoom"], 6, 2, 12, 3.5] } });

    map.addSource("hosp", { type: "geojson", data: {
      type: "FeatureCollection",
      features: S.hospitals.map((h) => ({ type: "Feature", id: h.i,
        geometry: { type: "Point", coordinates: [h.lon, h.lat] },
        properties: { id: h.id, name: h.name, er: h.er, border: !!h.border } })) } });
    map.addLayer({ id: "hosp-pt", type: "circle", source: "hosp",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 3.5, 10, 7, 14, 9],
        "circle-color": ["case",
          ["boolean", ["feature-state", "hit"], false], "#c62828",
          ["!=", ["feature-state", "sel"], null], ["to-color", ["feature-state", "sel"]],
          ["get", "border"], "#ffffff",
          "#37474f"],
        "circle-opacity": ["case", ["boolean", ["feature-state", "dim"], false], 0.25, 1],
        // hospitals in neighbouring states: hollow dots
        "circle-stroke-color": ["case", ["get", "border"], "#37474f", "#ffffff"],
        "circle-stroke-width": 2 } });
    map.addLayer({ id: "hosp-label", type: "symbol", source: "hosp", minzoom: 9,
      layout: { "text-field": ["get", "name"], "text-size": 11, "text-offset": [0, 1.1], "text-anchor": "top", "text-optional": true },
      paint: { "text-color": "#263238", "text-halo-color": "#fff", "text-halo-width": 1.5 } });

    const popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
    map.on("mouseenter", "hosp-pt", (e) => {
      map.getCanvas().style.cursor = "pointer";
      const h = S.byId.get(e.features[0].properties.id);
      popup.setLngLat([h.lon, h.lat]).setHTML(`<strong>${esc(h.name)}</strong><br>${esc(h.city)}, ${esc(h.state)} · ${esc(h.type || "")}${h.er ? " · ER" : ""}<br><em>${h.border ? "Neighbouring state: counted as a destination for residents of the processed state" : "Click to show its service area"}</em>`).addTo(map);
    });
    map.on("mouseleave", "hosp-pt", () => { map.getCanvas().style.cursor = ""; popup.remove(); });

    // hover on the overlap layer: how many hospitals here
    const tip = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 6, className: "tip" });
    map.on("mousemove", "overlap-fill", (e) => {
      if (map.queryRenderedFeatures(e.point, { layers: ["hosp-pt"] }).length) return;
      const p = e.features[0].properties, k = bandIndex(S.t);
      const n = p[(useER() ? "e" : "a") + k];
      const incomplete = p.cu < S.t;
      tip.setLngLat(e.lngLat).setHTML(`<strong>${n}</strong> ${useER() ? "hospital" + (n === 1 ? "" : "s") + " with an ER" : "hospital" + (n === 1 ? "" : "s")} within ${S.t} min`
        + (incomplete ? `<br><span class="muted">May be more: a neighbouring state is not processed yet</span>` : "")).addTo(map);
    });
    map.on("mouseleave", "overlap-fill", () => tip.remove());

    map.on("click", "hosp-pt", (e) => {
      e.preventDefault();
      setMode("hosp");
      addHospital(e.features[0].properties.id, true);
    });
    map.on("click", (e) => {
      if (e.defaultPrevented) return;
      if (S.mode === "near") setPoint(e.lngLat.lat, e.lngLat.lng, false);
    });
  }

  // ---------- status, legends, filters ----------
  function renderStatus() {
    const done = S.status.states.filter((s) => s.status === "done");
    const when = S.status.built_at ? new Date(S.status.built_at).toLocaleDateString("en-US", { dateStyle: "medium" }) : "";
    $("status-line").textContent = done.length
      ? `Processed: ${done.map((s) => s.name).join(", ")} · ${S.status.hospitals_processed} hospitals · data version ${S.status.version} · updated ${when}`
      : "No state has finished processing yet.";
  }

  function renderAccessLegend() {
    $("legend").innerHTML = BLUE.map((c, k) => `<div style="background:${c}" title="${BANDS[k] - 10}–${BANDS[k]} min"></div>`).join("")
      + "<span><b>0–10 min</b><b>110–120 min</b></span>";
  }

  function renderHospLegend() {
    const box = $("hosp-legend");
    if (S.view === "overlap") {
      box.innerHTML = `<div class="lg-title">Hospitals reachable within ${S.t} min${useER() ? " (with an ER)" : ""}</div>
        <div class="lg-row">${OVERLAP.map((o) => `<span class="lg-item"><i style="background:${o.color}"></i>${o.label}</span>`).join("")}</div>
        <div class="lg-row"><span class="lg-item"><i style="background:${INCOMPLETE}"></i>may be more (neighbouring state not processed yet)</span></div>`;
    } else {
      box.innerHTML = `<div class="lg-title">Selected hospitals, ${S.t} min</div>
        <div class="lg-row"><span class="lg-item"><i style="background:${SEL_FILL};opacity:.35"></i>1 area</span>
        <span class="lg-item"><i style="background:${SEL_FILL};opacity:.58"></i>2 overlap</span>
        <span class="lg-item"><i style="background:${SEL_FILL};opacity:.73"></i>3 overlap</span>
        <span class="lg-item"><i style="background:${SEL_FILL};opacity:.82"></i>4+</span></div>
        <div class="hint">The more areas overlap, the darker the shading. Outline colours match the list.</div>`;
    }
  }

  function fillTypeFilter() {
    const types = [...new Set(S.hospitals.map((h) => h.type).filter(Boolean))].sort();
    $("f-type").insertAdjacentHTML("beforeend", types.map((t) => `<option>${esc(t)}</option>`).join(""));
  }

  function fillHospitalSearch() {
    $("hosp-names").innerHTML = S.hospitals.slice().sort((a, b) => a.name.localeCompare(b.name))
      .map((h) => `<option value="${esc(h.name)} — ${esc(h.city)}, ${esc(h.state)}"></option>`).join("");
  }

  const passes = (h) => (!$("f-er").checked || h.er) && (!$("f-type").value || h.type === $("f-type").value);
  const useER = () => $("o-er").checked;

  // ---------- lookup (near me) ----------
  async function shard(parent) {
    if (!S.shards.has(parent)) {
      S.shards.set(parent, fetch(`data/lookup/${parent}.json`).then((r) => (r.ok ? r.json() : {})).catch(() => ({})));
    }
    return S.shards.get(parent);
  }

  async function lookupCell(lat, lon) {
    const cell = h3.latLngToCell(lat, lon, S.res);
    const own = await shard(h3.cellToParent(cell, S.lres));
    if (own[cell]) return own[cell];
    // the exact hexagon may have no road (lake, forest): use the nearest hexagon that has one
    for (let k = 1; k <= 2; k++) {
      for (const c of ring(cell, k)) {
        const sh = await shard(h3.cellToParent(c, S.lres));
        if (sh[c]) return sh[c];
      }
    }
    return null;
  }
  function ring(c, k) { try { return h3.gridRingUnsafe(c, k); } catch { return h3.gridDisk(c, k); } }

  async function setPoint(lat, lon, fly) {
    S.point = { lat, lon };
    if (!S.marker) S.marker = new maplibregl.Marker({ color: "#c62828" });
    S.marker.setLngLat([lon, lat]).addTo(map);
    if (fly) map.flyTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), 8.5) });
    $("near-msg").textContent = "Looking up…";
    S.entry = await lookupCell(lat, lon);
    renderNear();
    writeHash();
  }

  function paintHospitals() {
    const selCol = new Map(S.sel.map((s) => [s.h.i, s.col]));
    let hit = null;
    if (S.mode === "near" && S.entry) {
      hit = new Set();
      for (let k = 1; k < S.entry.length; k += 2) {
        const h = S.hospitals[S.entry[k]];
        if (S.entry[k + 1] <= S.t && passes(h)) hit.add(h.i);
      }
    }
    S.hospitals.forEach((h) => map.setFeatureState({ source: "hosp", id: h.i }, {
      hit: S.mode === "near" && hit ? hit.has(h.i) : false,
      dim: S.mode === "near" && hit ? !hit.has(h.i) : false,
      sel: S.mode === "hosp" ? (selCol.get(h.i) || null) : null,
    }));
  }

  function renderNear() {
    if (!map.getSource("hosp")) return;
    paintHospitals();
    if (!S.point) return;
    const list = $("near-list"), msg = $("near-msg");
    list.innerHTML = "";
    msg.className = "msg";
    if (!S.entry) {
      msg.textContent = "No processed hospital is within 120 minutes of this place, or this place is off the road network (for example, on water). "
        + "Areas outside the processed states are added as the project expands.";
      return;
    }
    const cu = S.entry[0];
    const rows = [];
    for (let k = 1; k < S.entry.length; k += 2) {
      const h = S.hospitals[S.entry[k]], m = S.entry[k + 1];
      if (m <= S.t && passes(h)) rows.push([h, m]);
    }
    let text = `${rows.length} hospital${rows.length === 1 ? "" : "s"} within ${S.t} minutes.`;
    if (cu < S.t) {
      msg.className = "msg warn";
      text += ` Hospitals in neighbouring states are not processed yet. Some could be within ${S.t} minutes of this place; `
        + `this list is complete up to ${cu} minutes.`;
    }
    msg.textContent = text;
    const o = S.point;
    list.innerHTML = rows.map(([h, m]) => `
      <li data-id="${esc(h.id)}">
        <div class="top"><span class="name">${esc(h.name)}</span><span class="mins">${Math.round(m)} min</span></div>
        <div class="meta">${h.er ? '<span class="tag er">ER</span>' : ""}<span class="tag">${esc(h.type || "Hospital")}</span>${esc(h.address)}, ${esc(h.city)}${h.border ? ", " + esc(h.state) : ""}</div>
        <div class="links">
          <a href="https://www.google.com/maps/dir/?api=1&origin=${o.lat},${o.lon}&destination=${h.lat},${h.lon}" target="_blank" rel="noopener">Google Maps</a>
          <a href="https://maps.apple.com/?saddr=${o.lat},${o.lon}&daddr=${h.lat},${h.lon}" target="_blank" rel="noopener">Apple Maps</a>
          ${h.phone ? `<a href="tel:${esc(h.phone)}">${esc(h.phone)}</a>` : ""}
        </div>
      </li>`).join("");
    list.querySelectorAll("li").forEach((li) => li.addEventListener("click", (e) => {
      if (e.target.closest("a")) return;
      setMode("hosp"); addHospital(li.dataset.id, true);
    }));
  }

  // ---------- service areas: overlap of all hospitals ----------
  async function loadOverlap() {
    if (S.overlapLoaded) return;
    S.overlapLoaded = true;
    let d;
    try { d = await getJSON("data/overlap.json"); } catch { d = { cells: [] }; }
    const features = d.cells.map((c, j) => {
      const props = { cu: d.cu[j] };
      d.all[j].forEach((v, k) => { props["a" + k] = v; });
      d.er[j].forEach((v, k) => { props["e" + k] = v; });
      const ring = h3.cellToBoundary(c, true);   // [lng, lat], closed
      return { type: "Feature", geometry: { type: "Polygon", coordinates: [ring] }, properties: props };
    });
    map.getSource("overlap").setData({ type: "FeatureCollection", features });
  }

  function paintOverlap() {
    const key = (useER() ? "e" : "a") + bandIndex(S.t);
    const n = ["get", key];
    const steps = ["step", n, "rgba(0,0,0,0)", ...OVERLAP.flatMap((o) => [o.from, o.color])];
    map.setPaintProperty("overlap-fill", "fill-color",
      ["case", ["all", ["<", ["get", "cu"], S.t], [">", n, 0]], INCOMPLETE, steps]);
  }

  // ---------- service areas: selected hospitals ----------
  async function areaFC(id) {
    if (!S.areas.has(id)) {
      S.areas.set(id, getJSON(`data/areas/${encodeURIComponent(id)}.json`).catch(() => ({ type: "FeatureCollection", features: [] })));
    }
    return S.areas.get(id);
  }

  async function addHospital(id, fit) {
    const h = S.byId.get(id);
    if (!h) return;
    if (h.border) {
      setView("selected");
      $("hosp-card").innerHTML = `<p class="msg warn"><strong>${esc(h.name)}</strong> (${esc(h.city)}, ${esc(h.state)}) is in a neighbouring state.
        It is included as a destination for residents of the processed state, so it appears in "Hospitals near me" and in the overlap counts,
        but its own service area is computed only when ${esc(h.state)} is processed.</p>`;
      return;
    }
    if (!S.sel.some((s) => s.h.id === id)) {
      if (S.sel.length >= MAX_SEL) S.sel.shift();
      const used = new Set(S.sel.map((s) => s.col));
      S.sel.push({ h, col: SEL_COLORS.find((c) => !used.has(c)), fc: null });
    }
    S.focus = id;
    setView("selected");
    const s = S.sel.find((x) => x.h.id === id);
    s.fc = await areaFC(id);
    renderSelected(fit ? id : null);
  }

  function removeHospital(id) {
    S.sel = S.sel.filter((s) => s.h.id !== id);
    if (S.focus === id) S.focus = S.sel.length ? S.sel[S.sel.length - 1].h.id : null;
    renderSelected(null);
  }

  function bandFeature(fc, t) {
    return fc ? fc.features.find((f) => f.properties.band_min === t) : null;
  }

  function renderSelected(fitId) {
    if (!map.getSource("sel")) return;
    const feats = [];
    S.sel.forEach((s) => {
      const f = bandFeature(s.fc, S.t);
      if (f) feats.push({ ...f, properties: { ...f.properties, col: s.col } });
    });
    map.getSource("sel").setData({ type: "FeatureCollection", features: S.view === "selected" ? feats : [] });
    paintHospitals();

    $("sel-list").innerHTML = S.sel.length ? S.sel.map((s) => {
      const p = bandFeature(s.fc, S.t)?.properties;
      return `<li data-id="${esc(s.h.id)}" class="${s.h.id === S.focus ? "focus" : ""}">
        <i class="sw" style="border-color:${s.col}"></i>
        <span class="nm">${esc(s.h.name)}<small>${esc(s.h.city)}${p ? ` · ${fmt(p.residents_in_state)} residents within ${S.t} min` : ""}</small></span>
        <button class="x" title="Remove" aria-label="Remove ${esc(s.h.name)}">×</button></li>`;
    }).join("") : `<li class="empty">No hospital selected. Click hospitals on the map, or search above. You can add up to ${MAX_SEL}.</li>`;
    $("sel-list").querySelectorAll("li[data-id]").forEach((li) => {
      li.querySelector(".x").addEventListener("click", (e) => { e.stopPropagation(); removeHospital(li.dataset.id); });
      li.addEventListener("click", () => { S.focus = li.dataset.id; renderSelected(li.dataset.id); });
    });
    $("sel-clear").hidden = S.sel.length === 0;
    renderFocusCard();

    if (fitId) {
      const s = S.sel.find((x) => x.h.id === fitId);
      const f = s && bandFeature(s.fc, S.t);
      if (f) map.fitBounds(bbox(f), { padding: 40, maxZoom: 11, duration: 600 });
      else if (s) map.flyTo({ center: [s.h.lon, s.h.lat], zoom: 9 });
    }
    writeHash();
  }

  function renderFocusCard() {
    const s = S.sel.find((x) => x.h.id === S.focus);
    if (!s || S.view !== "selected") { $("hosp-card").innerHTML = ""; return; }
    const { h, fc } = s;
    const byBand = new Map((fc?.features || []).map((f) => [f.properties.band_min, f.properties]));
    const cur = byBand.get(S.t);
    const rows = BANDS.filter((b) => byBand.has(b)).map((b) => {
      const p = byBand.get(b);
      return `<tr class="${b === S.t ? "current" : ""}"><td>≤ ${b} min</td><td>${fmt(Math.round(p.area_km2))}</td>
        <td>${fmt(p.residents_in_state)}</td><td>${p.mean_hospitals_reachable == null ? "–" : Number(p.mean_hospitals_reachable).toFixed(2)}</td></tr>`;
    }).join("");
    $("hosp-card").innerHTML = `
      <div class="card">
        <h2>${esc(h.name)}</h2>
        <div class="meta">${esc(h.address)}, ${esc(h.city)}, ${esc(h.state)} ${esc(h.zip)}<br>
          ${esc(h.type || "")}${h.er ? " · Emergency department" : " · No emergency department listed"}${h.ownership ? " · " + esc(h.ownership) : ""}</div>
        ${cur ? `<p class="msg">Within <strong>${S.t} minutes</strong>: ${fmt(Math.round(cur.area_km2))} km² and
          <strong>${fmt(cur.residents_in_state)}</strong> ${esc(stateName(h.state))} residents. People in this area can reach on average
          <strong>${Number(cur.mean_hospitals_reachable).toFixed(2)}</strong> hospitals within the same time (1 = no overlap).</p>`
          : `<p class="msg">No area within ${S.t} minutes.</p>`}
        <table class="stats">
          <thead><tr><th>Band</th><th>Area km²</th><th>Residents</th><th>Hospitals reachable</th></tr></thead>
          <tbody>${rows}</tbody>
          <caption>Residents counts only people living in processed states (2020 Census). "Hospitals reachable" is the average number of hospitals a person in the band can reach within the same time, a measure of overlap and competition.</caption>
        </table>
      </div>`;
  }

  function stateName(usps) {
    const s = S.status.states.find((x) => x.usps === usps);
    return s ? s.name : usps;
  }

  function bbox(f) {
    let x0 = 180, y0 = 90, x1 = -180, y1 = -90;
    const walk = (c) => (typeof c[0] === "number"
      ? (x0 = Math.min(x0, c[0]), y0 = Math.min(y0, c[1]), x1 = Math.max(x1, c[0]), y1 = Math.max(y1, c[1]))
      : c.forEach(walk));
    walk(f.geometry.coordinates);
    return [[x0, y0], [x1, y1]];
  }

  // ---------- modes and views ----------
  function setView(v) {
    S.view = v;
    document.querySelectorAll(".seg button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === v)));
    $("view-overlap").hidden = v !== "overlap";
    $("view-selected").hidden = v !== "selected";
    applyLayers();
  }

  function applyLayers() {
    if (!map.getLayer("overlap-fill")) return;
    const showOverlap = S.mode === "hosp" && S.view === "overlap";
    if (showOverlap) { loadOverlap(); paintOverlap(); }
    map.setLayoutProperty("overlap-fill", "visibility", showOverlap ? "visible" : "none");
    const showSel = S.mode === "hosp" && S.view === "selected" ? "visible" : "none";
    map.setLayoutProperty("sel-fill", "visibility", showSel);
    map.setLayoutProperty("sel-line", "visibility", showSel);
    map.setPaintProperty("access-fill", "fill-opacity", S.mode === "hosp" ? 0.25 : 0.65);
    renderHospLegend();
    renderSelected(null);
  }

  function setMode(m) {
    S.mode = m;
    document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.mode === m)));
    $("mode-near").hidden = m !== "near";
    $("mode-hosp").hidden = m !== "hosp";
    if (S.marker) (m === "near" && S.point ? S.marker.addTo(map) : S.marker.remove());
    applyLayers();
    if (m === "near") renderNear();
    writeHash();
  }

  function writeHash() {
    let h = "";
    if (S.mode === "near" && S.point) h = `near/${S.point.lat.toFixed(5)}/${S.point.lon.toFixed(5)}/${S.t}`;
    else if (S.mode === "hosp" && S.view === "selected" && S.sel.length) h = `hospital/${S.sel.map((s) => s.h.id).join(",")}/${S.t}`;
    else if (S.mode === "hosp") h = `overlap/${S.t}`;
    history.replaceState(null, "", h ? `#${h}` : location.pathname);
  }

  async function readHash() {
    const p = location.hash.replace(/^#/, "").split("/");
    const t = Number(p[p.length - 1]);
    if (BANDS.includes(t)) { S.t = t; $("minutes").value = t; $("minutes-label").textContent = t; }
    if (p[0] === "near" && p.length >= 3) setPoint(Number(p[1]), Number(p[2]), true);
    else if (p[0] === "hospital" && p[1]) {
      setMode("hosp");
      const ids = p[1].split(",");
      for (const id of ids) await addHospital(id, id === ids[ids.length - 1]);
    } else if (p[0] === "overlap") { setMode("hosp"); setView("overlap"); }
  }

  // ---------- controls ----------
  window.addEventListener("hashchange", readHash);   // shared links opened in an already-open tab
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => { setView(b.dataset.view); writeHash(); }));
  $("minutes").addEventListener("input", (e) => {
    S.t = Number(e.target.value);
    $("minutes-label").textContent = S.t;
    if (S.mode === "near") renderNear();
    else { if (S.view === "overlap") paintOverlap(); renderHospLegend(); renderSelected(null); }
    writeHash();
  });
  $("f-er").addEventListener("change", renderNear);
  $("f-type").addEventListener("change", renderNear);
  $("o-er").addEventListener("change", () => { paintOverlap(); renderHospLegend(); });
  $("sel-clear").addEventListener("click", () => { S.sel = []; S.focus = null; renderSelected(null); });
  $("show-access").addEventListener("change", (e) => map.setLayoutProperty("access-fill", "visibility", e.target.checked ? "visible" : "none"));

  $("locate").addEventListener("click", () => {
    if (!navigator.geolocation) { $("near-msg").textContent = "Your browser cannot share its location. Type an address instead."; return; }
    $("near-msg").textContent = "Finding your location… (it stays in your browser and is never sent to us)";
    navigator.geolocation.getCurrentPosition(
      (p) => setPoint(p.coords.latitude, p.coords.longitude, true),
      () => { $("near-msg").textContent = "Location not available. Type an address or click the map."; },
      { enableHighAccuracy: false, timeout: 10000 });
  });

  $("addr-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("addr").value.trim();
    if (!q) return;
    $("near-msg").textContent = "Searching…";
    try {
      // OpenStreetMap Nominatim: free, max 1 request per second, attribution required
      const r = await getJSON(`https://nominatim.openstreetmap.org/search?format=jsonv2&countrycodes=us&limit=1&q=${encodeURIComponent(q)}`);
      if (!r.length) { $("near-msg").textContent = "Address not found. Try a town name or click the map."; return; }
      setPoint(Number(r[0].lat), Number(r[0].lon), true);
    } catch { $("near-msg").textContent = "Address search is unavailable right now. Click the map instead."; }
  });

  $("hosp-search").addEventListener("change", (e) => {
    const v = e.target.value;
    const h = S.hospitals.find((x) => `${x.name} — ${x.city}, ${x.state}` === v)
      || S.hospitals.find((x) => x.name.toLowerCase().includes(v.toLowerCase()));
    if (h) { addHospital(h.id, true); e.target.value = ""; }
  });

  init().catch((err) => {
    console.error(err);
    $("status-line").textContent = "Could not load data. If the pipeline has not finished a state yet, there is nothing to show.";
  });
})();
