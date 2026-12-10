/* Hospital Access – browser app. No server: everything is read from static files in data/. */
(() => {
  "use strict";

  // 12-step sequential blue ramp (light = short drive, dark = long drive)
  const RAMP = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced",
                "#338ced", "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96"];
  const BANDS = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120];
  const colorExpr = (prop) => ["step", ["get", prop], RAMP[0],
    ...BANDS.slice(0, -1).flatMap((b, k) => [b + 0.0001, RAMP[k + 1]])];

  const S = {
    status: null, hospitals: [], byId: new Map(),
    mode: "near", t: 30, point: null, hosp: null, entry: null,
    res: 8, lres: 4, shards: new Map(), marker: null,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (n) => (n == null ? "–" : Number(n).toLocaleString("en-US"));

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
  map.addControl(new maplibregl.ScaleControl({ unit: "imperial" }), "bottom-right");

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
    renderLegend();
    await new Promise((ok) => (map.loaded() ? ok() : map.on("load", ok)));
    addLayers();
    readHash();
  }

  function addLayers() {
    map.addSource("access", { type: "geojson", data: "data/access.geojson" });
    map.addLayer({ id: "access-fill", type: "fill", source: "access",
      layout: { visibility: "none" },
      paint: { "fill-color": colorExpr("t"), "fill-opacity": 0.65 } });

    map.addSource("area", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    // Bands are drawn largest first, so each smaller band covers the larger ones like rings.
    map.addLayer({ id: "area-fill", type: "fill", source: "area",
      paint: { "fill-color": colorExpr("band_min"), "fill-opacity": 0.75 } });
    map.addLayer({ id: "area-line", type: "line", source: "area",
      paint: { "line-color": "#ffffff", "line-width": 0.8 } });
    // strong outline of the selected band, so the service area stands out on any background
    map.addLayer({ id: "area-edge", type: "line", source: "area",
      filter: ["==", ["get", "band_min"], 30],
      paint: { "line-color": "#0b3d7a", "line-width": ["interpolate", ["linear"], ["zoom"], 6, 2, 12, 3.5] } });

    map.addSource("hosp", { type: "geojson", data: {
      type: "FeatureCollection",
      features: S.hospitals.map((h) => ({ type: "Feature", id: h.i,
        geometry: { type: "Point", coordinates: [h.lon, h.lat] },
        properties: { id: h.id, name: h.name, er: h.er } })) } });
    map.addLayer({ id: "hosp-pt", type: "circle", source: "hosp",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 3.5, 10, 7, 14, 9],
        "circle-color": ["case", ["boolean", ["feature-state", "hit"], false], "#c62828",
          ["boolean", ["feature-state", "sel"], false], "#c62828", "#37474f"],
        "circle-opacity": ["case", ["boolean", ["feature-state", "dim"], false], 0.25, 1],
        "circle-stroke-color": "#ffffff", "circle-stroke-width": 2 } });
    map.addLayer({ id: "hosp-label", type: "symbol", source: "hosp", minzoom: 9,
      layout: { "text-field": ["get", "name"], "text-size": 11, "text-offset": [0, 1.1], "text-anchor": "top", "text-optional": true },
      paint: { "text-color": "#263238", "text-halo-color": "#fff", "text-halo-width": 1.5 } });

    const popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
    map.on("mouseenter", "hosp-pt", (e) => {
      map.getCanvas().style.cursor = "pointer";
      const h = S.byId.get(e.features[0].properties.id);
      popup.setLngLat([h.lon, h.lat]).setHTML(`<strong>${esc(h.name)}</strong><br>${esc(h.city)}, ${esc(h.state)} · ${esc(h.type || "")}${h.er ? " · ER" : ""}`).addTo(map);
    });
    map.on("mouseleave", "hosp-pt", () => { map.getCanvas().style.cursor = ""; popup.remove(); });
    map.on("click", "hosp-pt", (e) => { e.preventDefault(); setMode("hosp"); selectHospital(e.features[0].properties.id, true); });
    map.on("click", (e) => {
      if (e.defaultPrevented) return;
      if (S.mode === "near") setPoint(e.lngLat.lat, e.lngLat.lng, false);
    });
  }

  // ---------- status, legend, filters ----------
  function renderStatus() {
    const done = S.status.states.filter((s) => s.status === "done");
    const when = S.status.built_at ? new Date(S.status.built_at).toLocaleDateString("en-US", { dateStyle: "medium" }) : "";
    $("status-line").textContent = done.length
      ? `Processed: ${done.map((s) => s.name).join(", ")} · ${S.status.hospitals_processed} hospitals · data version ${S.status.version} · updated ${when}`
      : "No state has finished processing yet.";
  }

  function renderLegend() {
    $("legend").innerHTML = RAMP.map((c, k) => `<div style="background:${c}" title="${BANDS[k] - 10}–${BANDS[k]} min"></div>`).join("")
      + "<span><b>0–10 min</b><b>110–120 min</b></span>";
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

  // ---------- lookup ----------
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
      for (const c of h3.gridRingUnsafe ? safeRing(cell, k) : h3.gridDisk(cell, k)) {
        const sh = await shard(h3.cellToParent(c, S.lres));
        if (sh[c]) return sh[c];
      }
    }
    return null;
  }
  function safeRing(c, k) { try { return h3.gridRingUnsafe(c, k); } catch { return h3.gridDisk(c, k); } }

  // ---------- mode: near me ----------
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

  function clearStates() {
    S.hospitals.forEach((h) => map.setFeatureState({ source: "hosp", id: h.i }, { hit: false, dim: false, sel: false }));
  }

  function renderNear() {
    if (!S.point || !map.getSource("hosp")) return;
    clearStates();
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
    const hit = new Set(rows.map((r) => r[0].i));
    S.hospitals.forEach((h) => map.setFeatureState({ source: "hosp", id: h.i }, { hit: hit.has(h.i), dim: !hit.has(h.i) }));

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
        <div class="meta">${h.er ? '<span class="tag er">ER</span>' : ""}<span class="tag">${esc(h.type || "Hospital")}</span>${esc(h.address)}, ${esc(h.city)}</div>
        <div class="links">
          <a href="https://www.google.com/maps/dir/?api=1&origin=${o.lat},${o.lon}&destination=${h.lat},${h.lon}" target="_blank" rel="noopener">Google Maps</a>
          <a href="https://maps.apple.com/?saddr=${o.lat},${o.lon}&daddr=${h.lat},${h.lon}" target="_blank" rel="noopener">Apple Maps</a>
          ${h.phone ? `<a href="tel:${esc(h.phone)}">${esc(h.phone)}</a>` : ""}
        </div>
      </li>`).join("");
    list.querySelectorAll("li").forEach((li) => li.addEventListener("click", (e) => {
      if (e.target.closest("a")) return;
      setMode("hosp"); selectHospital(li.dataset.id, true);
    }));
  }

  // ---------- mode: hospital ----------
  async function selectHospital(id, fit) {
    const h = S.byId.get(id);
    if (!h) return;
    S.hosp = { h, fc: null };
    clearStates();
    map.setFeatureState({ source: "hosp", id: h.i }, { sel: true });
    $("hosp-search").value = `${h.name} — ${h.city}, ${h.state}`;
    try { S.hosp.fc = await getJSON(`data/areas/${encodeURIComponent(id)}.json`); }
    catch { S.hosp.fc = { type: "FeatureCollection", features: [] }; }
    renderHosp(fit);
    writeHash();
  }

  function renderHosp(fit) {
    const src = map.getSource("area");
    if (!src) return;
    if (S.mode !== "hosp" || !S.hosp) {
      src.setData({ type: "FeatureCollection", features: [] });
      map.setPaintProperty("access-fill", "fill-opacity", 0.65);
      return;
    }
    const { h, fc } = S.hosp;
    const shown = fc.features.filter((f) => f.properties.band_min <= S.t)
      .sort((a, b) => b.properties.band_min - a.properties.band_min);
    src.setData({ type: "FeatureCollection", features: shown });
    map.setFilter("area-edge", ["==", ["get", "band_min"], S.t]);
    // fade the overview layer while a service area is on screen
    map.setPaintProperty("access-fill", "fill-opacity", shown.length ? 0.25 : 0.65);
    const byBand = new Map(fc.features.map((f) => [f.properties.band_min, f.properties]));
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
          <strong>${fmt(cur.residents_in_state)}</strong> ${esc(stateName(h.state))} residents. In this area, people can reach on average
          <strong>${Number(cur.mean_hospitals_reachable).toFixed(2)}</strong> hospitals within the same time (1 = no overlap).</p>`
          : `<p class="msg">No area within ${S.t} minutes.</p>`}
        <table class="stats">
          <thead><tr><th>Band</th><th>Area km²</th><th>Residents</th><th>Hospitals reachable</th></tr></thead>
          <tbody>${rows}</tbody>
          <caption>Residents counts only people living in processed states (2020 Census). "Hospitals reachable" is the average number of hospitals a person in the band can reach within the same time, a measure of overlap and competition.</caption>
        </table>
      </div>`;
    if (fit && shown.length) {
      const b = bbox(shown[0]);
      map.fitBounds(b, { padding: 40, maxZoom: 11, duration: 600 });
    } else if (fit) {
      map.flyTo({ center: [h.lon, h.lat], zoom: 9 });
    }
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

  // ---------- modes, controls, URL ----------
  function setMode(m) {
    S.mode = m;
    document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.mode === m)));
    $("mode-near").hidden = m !== "near";
    $("mode-hosp").hidden = m !== "hosp";
    if (S.marker) (m === "near" && S.point ? S.marker.addTo(map) : S.marker.remove());
    if (m === "near") { renderHosp(false); renderNear(); if (!S.point) clearStates(); }
    else { clearStates(); if (S.hosp) map.setFeatureState({ source: "hosp", id: S.hosp.h.i }, { sel: true }); renderHosp(false); }
    writeHash();
  }

  function writeHash() {
    let h = "";
    if (S.mode === "near" && S.point) h = `near/${S.point.lat.toFixed(5)}/${S.point.lon.toFixed(5)}/${S.t}`;
    else if (S.mode === "hosp" && S.hosp) h = `hospital/${S.hosp.h.id}/${S.t}`;
    history.replaceState(null, "", h ? `#${h}` : location.pathname);
  }

  function readHash() {
    const p = location.hash.replace(/^#/, "").split("/");
    const t = Number(p[p.length - 1]);
    if (BANDS.includes(t)) { S.t = t; $("minutes").value = t; $("minutes-label").textContent = t; }
    if (p[0] === "near" && p.length >= 3) setPoint(Number(p[1]), Number(p[2]), true);
    else if (p[0] === "hospital" && p[1]) { setMode("hosp"); selectHospital(p[1], true); }
  }

  window.addEventListener("hashchange", readHash);   // shared links opened in an already-open tab
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  $("minutes").addEventListener("input", (e) => {
    S.t = Number(e.target.value);
    $("minutes-label").textContent = S.t;
    if (S.mode === "near") renderNear(); else renderHosp(false);
    writeHash();
  });
  $("f-er").addEventListener("change", renderNear);
  $("f-type").addEventListener("change", renderNear);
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
    if (h) selectHospital(h.id, true);
  });

  init().catch((err) => {
    console.error(err);
    $("status-line").textContent = "Could not load data. If the pipeline has not finished a state yet, there is nothing to show.";
  });
})();
