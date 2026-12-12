"use strict";

const byId = (id) => document.getElementById(id);
const seek = byId("seek");
const canvas = byId("map");
const ctx = canvas.getContext("2d");
const blocks = new Map();
const inFlight = new Set();
const standings = new Map();
let meta, selection, cursor = 0, rate = 1, playing = false, previousFrame, lastDraw;
let statePending = false, lastStateRequest = -Infinity, generation = 0, forecastVersion = 0;
const clock = (ms) => [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
  .map((part) => String(part).padStart(2, "0")).join(":");
const reading = (value, unit = "") => value == null ? "—" : `${value}${unit}`;
const phaseLabels = {green: "Grün", sc: "Safety Car", vsc: "Virtual Safety Car", suspended: "Unterbrochen",
  unknown: "Status offen"};

async function json(url) {
  const response = await fetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function invalidateForecast() {
  forecastVersion++;
  byId("forecast-result").hidden = true;
}

function seekTo(next) {
  cursor = Math.max(0, Math.min(next, meta.duration_ms));
  generation++;
  lastStateRequest = -Infinity;
  invalidateForecast();
  showClock();
  requestState();
  preload();
}

function showClock() {
  seek.value = String(cursor);
  byId("clock").textContent = clock(cursor);
}

function toggle() {
  if (cursor >= meta.duration_ms && !playing) seekTo(0);
  playing = !playing;
  byId("play").textContent = playing ? "Pause" : "Start";
}

function jumpLap(direction) {
  const target = direction > 0
    ? meta.lap_markers_ms.find((point) => point > cursor + 350)
    : meta.lap_markers_ms.findLast((point) => point < cursor - 350);
  seekTo(target ?? (direction > 0 ? meta.duration_ms : 0));
}

function preload() {
  const index = Math.floor(cursor / meta.block_ms);
  const limit = Math.floor(meta.duration_ms / meta.block_ms);
  for (const id of [index, index + 1, index - 1]) {
    if (id < 0 || id > limit || blocks.has(id) || inFlight.has(id) || inFlight.size >= 6) continue;
    inFlight.add(id);
    json(`/api/positions?block=${id}`).then((data) => {
      blocks.delete(id);
      blocks.set(id, data);
      if (blocks.size > 24) blocks.delete(blocks.keys().next().value);
    }).catch(showError).finally(() => inFlight.delete(id));
  }
}

function lookup(samples, now) {
  if (!samples?.length) return null;
  let lo = 0, hi = samples.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (samples[mid][0] <= now) lo = mid + 1; else hi = mid;
  }
  if (lo === 0 || now - samples[lo - 1][0] > 1700) return null;
  const [time, x, y] = samples[lo - 1];
  if (!samples[lo] || samples[lo][0] - time > 1700) return [x, y];
  const [next, nx, ny] = samples[lo];
  const mix = (now - time) / (next - time);
  return [x + mix * (nx - x), y + mix * (ny - y)];
}

function draw() {
  const width = canvas.clientWidth, height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  const positioned = blocks.get(Math.floor(cursor / meta.block_ms));
  if (lastDraw?.cursor === cursor && lastDraw.selection === selection && lastDraw.positioned === positioned
      && lastDraw.width === width && lastDraw.height === height && lastDraw.scale === scale) return;
  lastDraw = {cursor, selection, positioned, width, height, scale};
  if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
  }
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = "#1c281d"; ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = 0; x < width; x += 38) { ctx.moveTo(x, 0); ctx.lineTo(x, height); }
  for (let y = 0; y < height; y += 38) { ctx.moveTo(0, y); ctx.lineTo(width, y); }
  ctx.stroke();

  const path = meta.track.points;
  const [minX, maxX, minY, maxY] = meta.bounds;
  const zoom = Math.min((width * .84) / (maxX - minX || 1), (height * .81) / (maxY - minY || 1));
  const project = ([x, y]) => [width / 2 + (x - (minX + maxX) / 2) * zoom,
    height / 2 - (y - (minY + maxY) / 2) * zoom];
  ctx.beginPath();
  path.forEach((point, index) => {
    const [x, y] = project(point);
    if (index) ctx.lineTo(x, y); else ctx.moveTo(x, y);
  });
  ctx.closePath();
  ctx.lineJoin = "round";
  ctx.strokeStyle = "#344137"; ctx.lineWidth = 14; ctx.stroke();
  ctx.strokeStyle = "#778274"; ctx.lineWidth = 2; ctx.stroke();

  for (const d of meta.drivers) {
    const point = lookup(positioned?.[d.number], cursor);
    if (!point) continue;
    const [x, y] = project(point);
    const isSelected = d.number === selection;
    ctx.beginPath(); ctx.arc(x, y, isSelected ? 7 : 4, 0, Math.PI * 2);
    ctx.fillStyle = /^[a-f\d]{6}$/i.test(d.colour || "") ? "#" + d.colour : "#b6c4ac";
    ctx.fill();
    if (isSelected) {
      ctx.strokeStyle = "#f4f8e9"; ctx.lineWidth = 2; ctx.stroke();
      ctx.font = "700 12px system-ui"; ctx.textBaseline = "middle";
      ctx.strokeStyle = "#111711"; ctx.lineWidth = 4;
      ctx.strokeText(d.code, x + 12, y); ctx.fillStyle = "#f4f8e9"; ctx.fillText(d.code, x + 12, y);
    }
  }
}

function dictionary(target, values) {
  const fragment = document.createDocumentFragment();
  for (const [label, value] of values) {
    const key = document.createElement("dt"), result = document.createElement("dd");
    key.textContent = label;
    result.textContent = value;
    fragment.append(key, result);
  }
  target.replaceChildren(fragment);
}

function gap(value) {
  if (value == null) return "—";
  const seconds = Number(value);
  return Number.isFinite(seconds) ? `+${seconds.toFixed(3)}` : value;
}

function selectDriver(driver) {
  selection = driver;
  byId("driver").value = String(selection);
  invalidateForecast();
  lastStateRequest = -Infinity;
  requestState();
}

function renderState(state) {
  const body = byId("leaderboard");
  for (const [index, item] of state.drivers.entries()) {
    let line = standings.get(item.driver);
    if (!line) {
      line = document.createElement("tr");
      for (let i = 0; i < 5; i++) line.insertCell();
      line.tabIndex = 0;
      line.addEventListener("click", () => selectDriver(item.driver));
      line.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectDriver(item.driver); }
      });
      standings.set(item.driver, line);
    }
    const parts = [reading(item.position), item.code,
      item.position === 1 ? "Leader" : gap(item.gap?.gap_to_leader), gap(item.gap?.interval),
      item.tyres?.compound ? `${item.tyres.compound.slice(0, 1)} · ${reading(item.tyres.age)}` : "—"];
    parts.forEach((part, i) => { if (line.cells[i].textContent !== part) line.cells[i].textContent = part; });
    line.cells[4].className = "tyre";
    line.cells[4].dataset.compound = item.tyres?.compound || "";
    line.title = `Runde ${reading(item.lap)} · ${reading(item.tyres?.compound)}`;
    line.setAttribute("aria-selected", String(item.driver === selection));
    if (body.rows[index] !== line) {
      body.insertBefore(line, body.rows[index] || null);
    }
  }
  const driver = state.drivers.find((row) => row.driver === selection);
  const data = driver?.telemetry;
  dictionary(byId("telemetry"), [["Runde", reading(driver?.lap)], ["Geschwindigkeit", reading(data?.speed, " km/h")],
    ["Gang", reading(data?.n_gear)], ["Drehzahl", reading(data?.rpm, " rpm")], ["Gas", reading(data?.throttle, " %")],
    ["Bremse", data?.brake == null ? "—" : data.brake ? "Aktiv" : "Aus"], ["DRS (Quellcode)", reading(data?.drs)]]);
  const pit = driver?.last_pit;
  byId("stop").textContent = pit ? `Letzter Stopp · L${pit.lap_number} · ${clock(pit.at_ms)} · Boxengasse ${reading(pit.lane_duration ?? pit.pit_duration, " s")} · Stand ${reading(pit.stop_duration, " s")}` : "Kein Stopp gemeldet";
  const w = state.weather;
  dictionary(byId("weather"), [["Strecke", reading(w?.track_temperature, " °C")], ["Luft", reading(w?.air_temperature, " °C")],
    ["Luftfeuchte", reading(w?.humidity, " %")], ["Wind", reading(w?.wind_speed, " m/s")],
    ["Regen", w?.rainfall == null ? "—" : w.rainfall ? "Ja" : "Nein"]]);
  byId("track-status").textContent = phaseLabels[state.status?.status || "unknown"];
  const leaderLap = Math.max(0, ...state.drivers.map((row) => row.lap ?? 0));
  byId("race-detail").textContent = `${meta.season} · GP ${meta.round}${leaderLap ? ` · Runde ${leaderLap}` : ""}`;
  byId("events").replaceChildren(...state.events.map((event) => {
    const li = document.createElement("li"), time = document.createElement("time");
    time.textContent = clock(Math.max(0, event.at_ms)); li.append(time, event.message);
    return li;
  }));
}

function requestState() {
  const now = performance.now();
  if (statePending || now - lastStateRequest < 190) return;
  lastStateRequest = now;
  const id = generation;
  statePending = true;
  json(`/api/state?t_ms=${Math.round(cursor)}`).then((data) => {
    if (id === generation) renderState(data);
  }).catch((error) => { if (id === generation) showError(error); })
    .finally(() => {
      statePending = false;
      if (id !== generation) requestState();
    });
}

function tick(timestamp) {
  if (playing && previousFrame != null) {
    cursor = Math.min(meta.duration_ms, cursor + (timestamp - previousFrame) * rate);
    if (cursor >= meta.duration_ms) toggle();
    showClock(); preload(); requestState();
  }
  previousFrame = timestamp;
  draw();
  requestAnimationFrame(tick);
}

function showError(error) {
  byId("error").hidden = false;
  byId("error").textContent = error.message;
}

async function start() {
  meta = await json("/api/meta");
  const points = meta.track.points;
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  meta.bounds = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  byId("race-title").textContent = meta.name;
  byId("race-detail").textContent = `${meta.season} · GP ${meta.round}`;
  byId("circuit").textContent = meta.circuit;
  byId("coverage").textContent = `${meta.coverage.location} Position · ${meta.coverage.telemetry} Telemetrie`;
  byId("duration").textContent = clock(meta.duration_ms);
  seek.max = String(meta.duration_ms);
  for (const id of ["seek", "play", "back", "forward"]) byId(id).disabled = false;
  selection = meta.drivers.find((d) => d.number === meta.track.driver_number)?.number ?? meta.drivers[0].number;
  for (const d of meta.drivers) {
    const option = document.createElement("option"); option.value = d.number; option.textContent = d.name;
    byId("driver").append(option);
  }
  byId("driver").value = String(selection);
  byId("driver").addEventListener("change", (event) => selectDriver(Number(event.target.value)));
  seek.addEventListener("input", () => seekTo(Number(seek.value)));
  byId("play").addEventListener("click", toggle);
  byId("back").addEventListener("click", () => jumpLap(-1));
  byId("forward").addEventListener("click", () => jumpLap(1));
  byId("speed").addEventListener("change", (event) => { rate = Number(event.target.value); });
  byId("forecast").hidden = !meta.forecast_available;
  byId("forecast").addEventListener("click", async () => {
    if (playing) toggle();
    const id = ++forecastVersion;
    const target = byId("forecast-result"); target.hidden = false; target.textContent = "Prognose wird berechnet …";
    try {
      const result = await json(`/api/forecast?t_ms=${Math.round(cursor)}&driver=${selection}`);
      if (id !== forecastVersion) return;
      const prediction = result.prediction;
      const point = prediction.expected_seconds;
      const range = prediction.lower_seconds != null
        ? ` (Intervall ${prediction.lower_seconds.toFixed(1)}–${prediction.upper_seconds.toFixed(1)} s)` : "";
      target.textContent = point == null ? prediction.warnings.join(" ") :
        `Runde ${result.state.lap_number} · ${point.toFixed(2)} s${range} · Stand ${clock(cursor)}`;
      target.title = prediction.warnings.join(" ");
    } catch (error) {
      if (id === forecastVersion) target.textContent = error.message;
    }
  });
  requestState(); preload(); requestAnimationFrame(tick);
}

start().catch(showError);
