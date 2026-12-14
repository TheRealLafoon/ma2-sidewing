"use strict";
// Timecode editor: piano roll of executor tracks; points carry a timecode action.
// The server owns the document; every edit sends the whole doc (tcSet).

const FPS = 30;
const COLORS = ["--t1", "--t2", "--t3", "--t4", "--t5", "--t6", "--t7", "--t8"];
const $ = (id) => document.getElementById(id);

let ws = null;
let doc = null;              // {name, length, bpm, offset, slot, tracks:[{exec,name,sequence,events:[{time,command,cue}],
                             //   faders:[{command, points:[{time, level}]}]}]}
let commands = [];           // [{name, needsCue}]
let faderNames = [];         // ["Master", "Rate", "Speed", "Temp"]
let executors = [];          // [{exec, name, sequence}]
let pxPerSec = 120;
let selected = null;         // {t, e} for an event, {t, f, p} for a fader point
let consoleSlots = null;     // Set of Timecode numbers existing on the console (from tcList)
let onTcList = null;         // one-shot callback for the next tcList answer
const FADER_H = 72;          // must match .lane.fader height
const FADER_PAD = 8;
let dragging = false;
let sendTimer = null;

// ---------------------------------------------------------------- connection
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { setConn(true); send({ type: "tcList" }); };
  ws.onclose = () => { setConn(false); setTimeout(connect, 1000); };
  ws.onmessage = (m) => onMessage(JSON.parse(m.data));
}
function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }
function setConn(ok, ctl) {
  $("conn").className = "dot" + (ok ? (ctl === false ? " half" : " ok") : "");
}

function onMessage(msg) {
  switch (msg.type) {
    case "state":
      executors = msg.executors || [];
      setConn(true, msg.connection && msg.connection.control);
      break;
    case "executors": executors = msg.executors; break;
    case "connection": setConn(true, msg.control); break;
    case "tcState":
      commands = msg.commands;
      faderNames = msg.faders || [];
      if (!dragging) { doc = msg.doc; clampSelection(); render(); }
      break;
    case "tcList":
      consoleSlots = new Set(msg.timecodes.map((t) => t.slot));
      fillPick(msg.timecodes);
      if (onTcList) { const cb = onTcList; onTcList = null; cb(msg.timecodes); }
      updateSlotHint();
      break;
    case "info":
      toast(msg.message, true);
      if (msg.message.startsWith("Envoy")) send({ type: "tcList" });  // a new TC may now exist
      break;
    case "error": toast(msg.message); break;
  }
}

function pushDoc(delay = 250) {
  clearTimeout(sendTimer);
  sendTimer = setTimeout(() => send({ type: "tcSet", doc }), delay);
}

// ---------------------------------------------------------------- time helpers
const beatLen = () => 60 / doc.bpm;
const frameSnap = (t) => Math.max(0, Math.round(t * FPS) / FPS);
function quantum() {
  const v = $("snap").value;
  if (v === "frame") return 1 / FPS;
  if (v === "bar") return beatLen() * 4;
  if (v === "beat") return beatLen();
  return beatLen() * 4 / Number(v);
}
function snap(t) {
  // kept audio markers are magnetic and win over the grid
  if (typeof markerSnap === "function") {
    const m = markerSnap(t);
    if (m != null) return m;
  }
  const q = quantum();
  return frameSnap(doc.offset + Math.round((t - doc.offset) / q) * q);
}
function musical(t) {
  const b = (t - doc.offset) / beatLen();
  if (b < 0) return `${t.toFixed(2)} s`;
  const bar = Math.floor(b / 4) + 1;
  const beat = Math.floor(b % 4) + 1;
  const six = Math.floor((b % 1) * 4 + 1e-6) + 1;
  return `${bar}.${beat}.${six}`;
}
const fmtSec = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`;

// ---------------------------------------------------------------- rendering
function render() {
  if (!doc) return;
  for (const [id, key] of [["tcName", "name"], ["tcSlot", "slot"], ["bpm", "bpm"], ["offset", "offset"], ["length", "length"]]) {
    if (document.activeElement !== $(id)) $(id).value = doc[key];
  }
  updateSlotHint();
  const width = Math.ceil((doc.length + 2) * pxPerSec);
  renderRuler(width);
  renderTracks(width);
  if (typeof renderAudio === "function") renderAudio(width);   // timecode-audio.js
  renderInspector();
}

function gridTimes(width) {
  // returns [{t, kind}] for the visible grid; skip levels that would be too dense
  const out = [];
  const bl = beatLen();
  const q = quantum();
  const step = q * pxPerSec >= 8 ? q : (bl * pxPerSec >= 8 ? bl : bl * 4);
  const end = width / pxPerSec;
  const first = Math.ceil((0 - doc.offset) / step - 1e-9);
  for (let i = first; doc.offset + i * step <= end; i++) {
    const t = doc.offset + i * step;
    if (t < 0) continue;
    const beats = (t - doc.offset) / bl;
    const kind = Math.abs(beats / 4 - Math.round(beats / 4)) < 1e-6 ? "bar"
      : Math.abs(beats - Math.round(beats)) < 1e-6 ? "beat" : "sub";
    out.push({ t, kind });
  }
  return out;
}

function renderRuler(width) {
  const r = $("ruler");
  r.style.width = width + "px";
  r.innerHTML = "";
  const barPx = beatLen() * 4 * pxPerSec;
  const every = Math.max(1, Math.ceil(60 / barPx));     // label at least 60 px apart
  for (const g of gridTimes(width)) {
    if (g.kind !== "bar") continue;
    const n = Math.round((g.t - doc.offset) / (beatLen() * 4)) + 1;
    if ((n - 1) % every) continue;
    const m = document.createElement("div");
    m.className = "mark bar";
    m.style.left = g.t * pxPerSec + "px";
    m.textContent = n;
    r.appendChild(m);
  }
  const secEvery = pxPerSec >= 60 ? 1 : pxPerSec >= 20 ? 5 : 15;
  for (let s = 0; s * pxPerSec < width; s += secEvery) {
    const m = document.createElement("div");
    m.className = "sec";
    m.style.left = s * pxPerSec + "px";
    m.textContent = fmtSec(s).replace(/\.00$/, "");
    r.appendChild(m);
  }
}

function renderTracks(width) {
  const heads = $("heads");
  const lanes = $("lanes");
  heads.innerHTML = "";
  lanes.innerHTML = "";
  lanes.style.width = width + "px";
  const grid = gridTimes(width);
  doc.tracks.forEach((tr, ti) => {
    const color = `var(${COLORS[ti % COLORS.length]})`;
    const h = document.createElement("div");
    h.className = "thead";
    h.style.setProperty("--tc", color);
    h.innerHTML = `<div class="tname"></div><button class="btn small addf" title="Ajouter une courbe de fader (Master, Rate…)">F+</button><button class="btn small del" title="Supprimer la track">✕</button>`;
    h.querySelector(".tname").innerHTML = `${esc(tr.name || "Exec")}<small>${esc(tr.exec)}${tr.sequence ? " · Seq " + tr.sequence : ""}</small>`;
    h.querySelector(".del").onclick = () => removeTrack(ti);
    h.querySelector(".addf").onclick = () => addFader(ti);
    heads.appendChild(h);

    const lane = document.createElement("div");
    lane.className = "lane";
    lane.style.setProperty("--tc", color);
    for (const g of grid) {
      const l = document.createElement("div");
      l.className = "gridline " + g.kind;
      l.style.left = g.t * pxPerSec + "px";
      lane.appendChild(l);
    }
    const endShade = document.createElement("div");
    endShade.className = "playend";
    endShade.style.left = doc.length * pxPerSec + "px";
    lane.appendChild(endShade);
    tr.events.forEach((ev, ei) => lane.appendChild(eventEl(ti, ei, ev)));
    lane.addEventListener("pointerdown", (e) => { if (e.target === lane || e.target.classList.contains("gridline")) addEventAt(ti, e, lane); });
    lanes.appendChild(lane);

    (tr.faders || []).forEach((fd, fi) => {
      const [fh, fl] = faderRow(ti, fi, fd, width, grid, color);
      heads.appendChild(fh);
      lanes.appendChild(fl);
    });
  });
}

// ---------------------------------------------------------------- fader curves
const SVG_NS = "http://www.w3.org/2000/svg";
const levelY = (lv) => FADER_PAD + (1 - lv) * (FADER_H - 2 * FADER_PAD);

// (Re)draw a fader curve; also called on every drag move so the line follows the point.
function drawCurve(svg, points, width) {
  svg.replaceChildren();
  const pts = [...points].sort((a, b) => a.time - b.time);
  if (!pts.length) return;
  // the console holds the last level after the last point (drawn dashed)
  const xy = pts.map((p) => `${p.time * pxPerSec},${levelY(p.level)}`).join(" ");
  const last = pts[pts.length - 1];
  const area = document.createElementNS(SVG_NS, "polygon");
  area.setAttribute("points", `${pts[0].time * pxPerSec},${FADER_H} ${xy} ${last.time * pxPerSec},${FADER_H}`);
  area.setAttribute("class", "area");
  const line = document.createElementNS(SVG_NS, "polyline");
  line.setAttribute("points", xy);
  line.setAttribute("class", "line");
  const hold = document.createElementNS(SVG_NS, "line");
  hold.setAttribute("x1", last.time * pxPerSec);
  hold.setAttribute("x2", width);
  hold.setAttribute("y1", levelY(last.level));
  hold.setAttribute("y2", levelY(last.level));
  hold.setAttribute("class", "hold");
  svg.append(area, line, hold);
}
const yLevel = (y) => Math.min(1, Math.max(0, 1 - (y - FADER_PAD) / (FADER_H - 2 * FADER_PAD)));

function faderRow(ti, fi, fd, width, grid, color) {
  const h = document.createElement("div");
  h.className = "thead fader";
  h.style.setProperty("--tc", color);
  const sel = document.createElement("select");
  sel.className = "sel fsel";
  const used = new Set(doc.tracks[ti].faders.map((f) => f.command));
  for (const n of faderNames) if (n === fd.command || !used.has(n)) sel.add(new Option(n, n));
  sel.value = fd.command;
  sel.onchange = () => { fd.command = sel.value; render(); pushDoc(0); };
  const del = document.createElement("button");
  del.className = "btn small";
  del.title = "Supprimer cette courbe";
  del.textContent = "✕";
  del.onclick = () => removeFader(ti, fi);
  h.append(sel, del);

  const lane = document.createElement("div");
  lane.className = "lane fader";
  lane.style.setProperty("--tc", color);
  for (const g of grid) {
    const l = document.createElement("div");
    l.className = "gridline " + g.kind;
    l.style.left = g.t * pxPerSec + "px";
    lane.appendChild(l);
  }
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "curve");
  svg.setAttribute("width", width);
  svg.setAttribute("height", FADER_H);
  drawCurve(svg, fd.points, width);
  lane.appendChild(svg);
  const pts = fd.points;
  pts.forEach((p, pi) => {
    const k = document.createElement("div");
    k.className = "knot" + (selected && selected.t === ti && selected.f === fi && selected.p === pi ? " picked" : "");
    k.style.left = p.time * pxPerSec + "px";
    k.style.top = levelY(p.level) + "px";
    k.title = `${musical(p.time)} · ${p.time.toFixed(2)} s · ${Math.round(p.level * 100)} %`;
    k.addEventListener("pointerdown", (e) => startKnotDrag(e, ti, fi, pi, k, lane));
    lane.appendChild(k);
  });
  lane.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".knot")) return;
    const r = lane.getBoundingClientRect();
    const p = { time: snap((e.clientX - r.left) / pxPerSec), level: Math.round(yLevel(e.clientY - r.top) * 100) / 100 };
    fd.points.push(p);
    fd.points.sort((a, b) => a.time - b.time);
    selected = { t: ti, f: fi, p: fd.points.indexOf(p) };
    if (p.time > doc.length - 1) doc.length = Math.ceil(p.time + 4);
    render();
    pushDoc(0);
  });
  return [h, lane];
}

function startKnotDrag(e, ti, fi, pi, el, lane) {
  e.preventDefault();
  e.stopPropagation();
  selected = { t: ti, f: fi, p: pi };
  document.querySelectorAll(".picked").forEach((x) => x.classList.remove("picked"));
  el.classList.add("picked");
  renderInspector();
  const fd = doc.tracks[ti].faders[fi];
  const p = fd.points[pi];
  const r = lane.getBoundingClientRect();
  const x0 = e.clientX;
  const t0 = p.time;
  let moved = false;
  el.setPointerCapture(e.pointerId);
  el.onpointermove = (m) => {
    if (!moved && Math.abs(m.clientX - x0) < 3 && Math.abs(m.clientY - e.clientY) < 3) return;
    moved = dragging = true;
    p.time = snap(Math.max(0, t0 + (m.clientX - x0) / pxPerSec));
    p.level = Math.round(yLevel(m.clientY - r.top) * 100) / 100;
    el.style.left = p.time * pxPerSec + "px";
    el.style.top = levelY(p.level) + "px";
    const svg = lane.querySelector("svg.curve");
    if (svg) drawCurve(svg, fd.points, Number(svg.getAttribute("width")));
    renderInspector();
  };
  el.onpointerup = el.onpointercancel = () => {
    el.onpointermove = el.onpointerup = el.onpointercancel = null;
    dragging = false;
    if (moved) {
      fd.points.sort((a, b) => a.time - b.time);
      selected = { t: ti, f: fi, p: fd.points.indexOf(p) };
      if (p.time > doc.length - 1) doc.length = Math.ceil(p.time + 4);
      render();
      pushDoc(0);
    }
  };
}

function addFader(ti) {
  const tr = doc.tracks[ti];
  tr.faders = tr.faders || [];
  const free = faderNames.filter((n) => !tr.faders.some((f) => f.command === n));
  if (!free.length) { toast("Toutes les courbes de fader existent déjà pour cette track"); return; }
  tr.faders.push({ command: free[0], points: [] });
  render();
  pushDoc(0);
}

function removeFader(ti, fi) {
  const fd = doc.tracks[ti].faders[fi];
  if (fd.points.length && !confirm(`Supprimer la courbe ${fd.command} et ses ${fd.points.length} points ?`)) return;
  doc.tracks[ti].faders.splice(fi, 1);
  selected = null;
  render();
  pushDoc(0);
}

function eventEl(ti, ei, ev) {
  const el = document.createElement("div");
  el.className = "ev" + (selected && selected.t === ti && selected.e === ei ? " picked" : "");
  el.style.left = ev.time * pxPerSec + "px";
  el.innerHTML = `<span>${esc(label(ev))}</span>`;
  el.title = `${musical(ev.time)} · ${ev.time.toFixed(2)} s · ${ev.command}${ev.cue != null ? " " + ev.cue : ""}`;
  el.addEventListener("pointerdown", (e) => startDrag(e, ti, ei, el));
  return el;
}

function label(ev) {
  const short = { "Go Back": "Go−", "Flash On": "Flash" }[ev.command] || ev.command;
  return ev.cue != null ? `${short} ${ev.cue}` : short;
}

// ---------------------------------------------------------------- editing
function addEventAt(ti, e, lane) {
  const rect = lane.getBoundingClientRect();
  const t = snap((e.clientX - rect.left) / pxPerSec);
  const tr = doc.tracks[ti];
  const last = selected && selected.t === ti ? tr.events[selected.e] : tr.events[tr.events.length - 1];
  const ev = { time: t, command: last ? last.command : "Go" };
  if (needsCue(ev.command)) ev.cue = last && last.cue != null ? last.cue : 1;
  tr.events.push(ev);
  sortTrack(ti, ev);
  if (t > doc.length - 1) doc.length = Math.ceil(t + 4);
  render();
  pushDoc(0);
}

function startDrag(e, ti, ei, el) {
  e.preventDefault();
  e.stopPropagation();
  selected = { t: ti, e: ei };
  document.querySelectorAll(".picked").forEach((x) => x.classList.remove("picked"));
  el.classList.add("picked");
  renderInspector();
  const ev = doc.tracks[ti].events[ei];
  const x0 = e.clientX;
  const t0 = ev.time;
  let moved = false;
  el.setPointerCapture(e.pointerId);
  el.onpointermove = (m) => {
    const dx = m.clientX - x0;
    if (!moved && Math.abs(dx) < 4) return;
    moved = dragging = true;
    el.classList.add("drag");
    ev.time = snap(Math.max(0, t0 + dx / pxPerSec));
    el.style.left = ev.time * pxPerSec + "px";
    $("insTime").value = ev.time.toFixed(3);
    $("insTitle").textContent = title(ti, ev);
  };
  el.onpointerup = el.onpointercancel = () => {
    el.onpointermove = el.onpointerup = el.onpointercancel = null;
    dragging = false;
    if (moved) {
      sortTrack(ti, ev);
      if (ev.time > doc.length - 1) doc.length = Math.ceil(ev.time + 4);
      render();
      pushDoc(0);
    }
  };
}

function sortTrack(ti, keep) {
  const evs = doc.tracks[ti].events;
  evs.sort((a, b) => a.time - b.time);
  selected = { t: ti, e: evs.indexOf(keep) };
}

function clampSelection() {
  if (!selected || !doc) return;
  const tr = doc.tracks[selected.t];
  const ok = tr && (selected.f != null
    ? tr.faders && tr.faders[selected.f] && tr.faders[selected.f].points[selected.p]
    : tr.events[selected.e]);
  if (!ok) selected = null;
}

const needsCue = (cmd) => (commands.find((c) => c.name === cmd) || {}).needsCue;
const title = (ti, ev) => `${doc.tracks[ti].name || doc.tracks[ti].exec} · ${musical(ev.time)}`;

function renderInspector() {
  const box = $("inspector");
  if (!selected) { box.hidden = true; return; }
  const tr = doc.tracks[selected.t];
  box.hidden = false;
  const isFader = selected.f != null;
  $("insCmdWrap").hidden = isFader;
  $("insLevelWrap").hidden = !isFader;
  if (isFader) {
    const fd = tr.faders[selected.f];
    const p = fd.points[selected.p];
    $("insTitle").textContent = `${tr.name || tr.exec} · ${fd.command} · ${musical(p.time)}`;
    if (document.activeElement !== $("insTime")) $("insTime").value = p.time.toFixed(3);
    if (document.activeElement !== $("insLevel")) $("insLevel").value = Math.round(p.level * 100);
    $("insCueWrap").hidden = true;
    return;
  }
  const ev = tr.events[selected.e];
  $("insTitle").textContent = title(selected.t, ev);
  if (document.activeElement !== $("insTime")) $("insTime").value = ev.time.toFixed(3);
  const sel = $("insCmd");
  if (sel.options.length !== commands.length) {
    sel.innerHTML = "";
    for (const c of commands) sel.add(new Option(c.name, c.name));
  }
  sel.value = ev.command;
  const cueOk = tr.sequence != null;
  $("insCueWrap").hidden = !cueOk;
  if (document.activeElement !== $("insCue")) $("insCue").value = ev.cue ?? "";
}

function editSelected(fn) {
  if (!selected) return;
  if (selected.f != null) {
    const fd = doc.tracks[selected.t].faders[selected.f];
    const p = fd.points[selected.p];
    fn(p);
    fd.points.sort((a, b) => a.time - b.time);
    selected.p = fd.points.indexOf(p);
  } else {
    const ev = doc.tracks[selected.t].events[selected.e];
    fn(ev);
    sortTrack(selected.t, ev);
  }
  render();
  pushDoc();
}

$("insTime").onchange = (e) => editSelected((ev) => { ev.time = frameSnap(Math.max(0, Number(e.target.value) || 0)); });
$("insLevel").onchange = (e) => editSelected((p) => { p.level = Math.min(100, Math.max(0, Number(e.target.value) || 0)) / 100; });
$("insCmd").onchange = (e) => editSelected((ev) => {
  ev.command = e.target.value;
  if (needsCue(ev.command) && ev.cue == null) ev.cue = 1;
});
$("insCue").onchange = (e) => editSelected((ev) => {
  const v = e.target.value.trim();
  if (v === "") delete ev.cue; else ev.cue = Math.max(0, Math.round(Number(v)));
});
$("insDelete").onclick = deleteSelected;

function deleteSelected() {
  if (!selected) return;
  if (selected.f != null) doc.tracks[selected.t].faders[selected.f].points.splice(selected.p, 1);
  else doc.tracks[selected.t].events.splice(selected.e, 1);
  selected = null;
  render();
  pushDoc(0);
}

function removeTrack(ti) {
  const tr = doc.tracks[ti];
  if (tr.events.length && !confirm(`Supprimer la track ${tr.name || tr.exec} et ses ${tr.events.length} points ?`)) return;
  doc.tracks.splice(ti, 1);
  selected = null;
  render();
  pushDoc(0);
}

$("addTrack").onclick = () => {
  const s = $("trackExec");
  s.innerHTML = "";
  const used = new Set(doc.tracks.map((t) => t.exec));
  for (const ex of executors) {
    if (used.has(ex.exec)) continue;
    s.add(new Option(`${ex.exec}  ${ex.name}${ex.sequence ? "  (Seq " + ex.sequence + ")" : ""}`, ex.exec));
  }
  if (!s.options.length) { toast("Aucun executor disponible (liste vide ou tous utilisés)"); return; }
  $("trackDialog").showModal();
};
$("trackDialog").addEventListener("close", () => {
  if ($("trackDialog").returnValue !== "ok") return;
  const ex = executors.find((x) => x.exec === $("trackExec").value);
  if (!ex) return;
  doc.tracks.push({ exec: ex.exec, name: ex.name, sequence: ex.sequence, events: [] });
  render();
  pushDoc(0);
});

// ---------------------------------------------------------------- top bar
function numField(id, key, min, max) {
  $(id).onchange = (e) => {
    const v = Number(e.target.value);
    if (!Number.isFinite(v)) return render();
    doc[key] = Math.min(max, Math.max(min, v));
    render();
    pushDoc(0);
  };
}
numField("bpm", "bpm", 20, 300);
numField("offset", "offset", 0, 36000);
numField("length", "length", 1, 36000);
numField("tcSlot", "slot", 1, 999);
$("tcSlot").onchange = (e) => { doc.slot = Math.max(1, Math.round(Number(e.target.value) || 1)); render(); pushDoc(0); };
$("tcName").onchange = (e) => { doc.name = e.target.value.trim() || "Timecode"; pushDoc(0); };
$("snap").onchange = render;
$("zoomIn").onclick = () => zoom(1.5);
$("zoomOut").onclick = () => zoom(1 / 1.5);

// Zoom by factor f. `anchorX` (px from the scroller's left edge) is the point that stays
// under the pointer; default is the centre of the view.
function zoom(f, anchorX) {
  const sc = $("scroller");
  const ax = anchorX != null ? anchorX : sc.clientWidth / 2;
  const t = (sc.scrollLeft + ax) / pxPerSec;
  pxPerSec = Math.min(1500, Math.max(4, pxPerSec * f));
  render();
  sc.scrollLeft = t * pxPerSec - ax;
}

// Shift + wheel on the ruler zooms horizontally around the pointer.
let wheelZoom = null;        // pending {f, x}, applied once per frame
$("ruler").addEventListener("wheel", (e) => {
  if (!e.shiftKey || !doc) return;
  e.preventDefault();
  const delta = e.deltaY || e.deltaX;          // some browsers turn shift+wheel into deltaX
  const px = e.deltaMode === 1 ? delta * 33 : delta;
  const x = e.clientX - $("scroller").getBoundingClientRect().left;
  if (wheelZoom) { wheelZoom.f *= Math.pow(1.0015, -px); wheelZoom.x = x; return; }
  wheelZoom = { f: Math.pow(1.0015, -px), x };
  requestAnimationFrame(() => {
    const z = wheelZoom;
    wheelZoom = null;
    zoom(z.f, z.x);
  });
}, { passive: false });

$("tcPick").onfocus = () => send({ type: "tcList" });
$("tcPick").onchange = (e) => { if (e.target.value) { $("tcSlot").value = e.target.value; $("tcSlot").onchange({ target: $("tcSlot") }); } };
function fillPick(items) {
  const s = $("tcPick");
  const keep = s.value;
  s.innerHTML = '<option value="">Console…</option>';
  for (const it of items) s.add(new Option(`TC ${it.slot} · ${it.name}`, it.slot));
  s.value = keep;
}

$("newTc").onclick = () => {
  const n = doc.tracks.reduce((a, t) => a + t.events.length + (t.faders || []).reduce((b, f) => b + f.points.length, 0), 0);
  if (n && !confirm(`Commencer un nouveau timecode ? Le document actuel (${n} points) sera remplacé dans l'éditeur (la console n'est pas modifiée).`)) return;
  onTcList = (items) => {
    const used = new Set(items.map((t) => t.slot));
    let slot = 1;
    while (used.has(slot)) slot++;
    doc = { name: `Timecode ${slot}`, length: 60, bpm: doc.bpm, offset: doc.offset, slot, tracks: [], audio: null };
    selected = null;
    render();
    pushDoc(0);
    toast(`Nouveau document pour le Timecode ${slot} : il sera créé dans la console au premier envoi.`, true);
  };
  send({ type: "tcList" });
};

// show whether the target slot already exists on the console
function updateSlotHint() {
  const el = $("tcSlot");
  if (!consoleSlots || !doc) { el.title = ""; el.classList.remove("newslot"); return; }
  const isNew = !consoleSlots.has(doc.slot);
  el.classList.toggle("newslot", isNew);
  el.title = isNew ? "Ce timecode n'existe pas encore : il sera créé à l'envoi" : "Ce timecode existe : l'envoi le remplacera";
}

$("load").onclick = () => {
  if (!confirm(`Remplacer le document par le Timecode ${doc.slot} de la console ?`)) return;
  selected = null;
  send({ type: "tcLoad", slot: doc.slot });
};
$("upload").onclick = () => {
  const n = doc.tracks.reduce((a, t) => a + t.events.length, 0);
  if (!confirm(`Écrire ${n} points dans le Timecode ${doc.slot} de la console ? Son contenu actuel sera remplacé.`)) return;
  clearTimeout(sendTimer);
  send({ type: "tcSet", doc });
  send({ type: "tcUpload" });
};

// sync the horizontal scroll of the heads column with the lanes
$("scroller").addEventListener("scroll", () => { $("heads").style.transform = `translateY(${-$("scroller").scrollTop}px)`; });

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, select, textarea")) return;
  if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); deleteSelected(); }
  if (e.key === "Escape") { selected = null; render(); }
  if (e.key === "+" || e.key === "=") zoom(1.5);
  if (e.key === "-") zoom(1 / 1.5);
});

// ---------------------------------------------------------------- misc
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
let toastTimer = null;
function toast(text, info) {
  const t = $("toast");
  t.textContent = text;
  t.className = "toast show" + (info ? " info" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = "toast" + (info ? " info" : "")), 3500);
}

connect();
