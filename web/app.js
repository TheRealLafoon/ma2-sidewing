"use strict";

const STEPS = 16;
const LONG_PRESS_MS = 450;
const $ = (id) => document.getElementById(id);

let state = null;
let ws = null;
let retry = 500;

// ---------------------------------------------------------------- websocket
function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { retry = 500; };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    setConn(false, false, true);
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 5000);
  };
}

function send(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
}

function onMessage(m) {
  switch (m.type) {
    case "state":
      state = m;
      render();
      break;
    case "position":
      if (state) { state.position = m.step; showPosition(m.step); }
      break;
    case "connection":
      if (state) { state.connection = { play: m.play, control: m.control }; renderConn(); }
      break;
    case "executors":
      if (state) { state.executors = m.executors; }
      break;
    case "stats":
      if (state) { state.stats = m; renderStats(); }
      break;
    case "error":
      toast(m.message);
      break;
  }
}

// ---------------------------------------------------------------- rendering
function trackColor(i) { return `var(--t${((i - 1) % 8) + 1})`; }

function targetLabel(t) {
  if (!t) return "aucune cible";
  const ex = (state.executors || []).find((e) => e.exec === t.exec);
  const act = { go: "Go", goback: "Go−", goto: `Goto ${t.cue}`, toggle: "Tgl", on: "On", off: "Off", top: "Top", flash: "Flash", temp: "Temp" }[t.action];
  return `${act} ${t.exec}${ex ? " · " + ex.name : ""}`;
}

// a step holds its own copy of a target: "custom" when it is not the track's default
function sameTarget(a, b) {
  return !!a && !!b && a.exec === b.exec && a.action === b.action &&
         (a.action !== "goto" || Number(a.cue) === Number(b.cue));
}
function isCustom(st, tr) { return !!st.target && !sameTarget(st.target, tr.defaultTarget); }

function render() {
  const grid = $("grid");
  grid.innerHTML = "";
  for (const tr of state.tracks) {
    const row = document.createElement("div");
    row.className = "track";
    row.dataset.track = tr.index;
    row.style.setProperty("--tc", trackColor(tr.index));

    const head = document.createElement("div");
    head.className = "head";
    const name = document.createElement("button");
    name.className = "name";
    name.innerHTML = `${esc(tr.name)}<small>${esc(targetLabel(tr.defaultTarget))}</small>`;
    name.onclick = () => openTrackDialog(tr.index);
    const mute = button("M", "btn ms mute" + (tr.muted ? " on" : ""), () => send({ type: "setTrack", track: tr.index, muted: !tr.muted }));
    const solo = button("S", "btn ms solo" + (tr.soloed ? " on" : ""), () => send({ type: "setTrack", track: tr.index, soloed: !tr.soloed }));
    head.append(name, mute, solo);

    const cells = document.createElement("div");
    cells.className = "cells";
    for (let b = 0; b < STEPS / 4; b++) {
      const beat = document.createElement("div");
      beat.className = "beat";
      for (let k = 1; k <= 4; k++) {
        const s = b * 4 + k;
        const st = tr.steps[s - 1];
        const c = document.createElement("div");
        c.className = "cell" + (st.active ? " active" : "") + (st.target ? " has-target" : "") +
          (isCustom(st, tr) ? " custom" : "");
        c.dataset.track = tr.index;
        c.dataset.step = s;
        if (k === 1) c.innerHTML = `<span class="lab">${b + 1}</span>`;
        beat.append(c);
      }
      cells.append(beat);
    }
    row.append(head, cells);
    grid.append(row);
  }
  renderSilent();
  renderTransport();
  renderConn();
  renderStats();
  if (state.position) showPosition(state.position);
}

function renderSilent() {
  const anySolo = state.tracks.some((t) => t.soloed);
  for (const tr of state.tracks) {
    const row = document.querySelector(`.track[data-track="${tr.index}"]`);
    if (row) row.classList.toggle("silent", tr.muted || (anySolo && !tr.soloed));
  }
}

function renderTransport() {
  $("play").classList.toggle("on", state.playing);
  if (document.activeElement !== $("bpm")) $("bpm").value = state.bpm.toFixed(2);
  const sw = Math.round(state.swing * 100);
  if (document.activeElement !== $("swing")) $("swing").value = sw;
  $("swing-val").textContent = `${sw}%`;
}

function setConn(play, control, wsDown) {
  const d = $("conn");
  d.classList.remove("ok", "half");
  if (wsDown) { d.title = "Serveur déconnecté"; return; }
  if (play && control) d.classList.add("ok");
  else if (play || control) d.classList.add("half");
  d.title = `play: ${play ? "OK" : "—"} · control: ${control ? "OK" : "—"}`;
}
function renderConn() { setConn(state.connection.play, state.connection.control, false); }

function renderStats() {
  const s = state.stats || {};
  $("stats").textContent = `latence p99 ${s.latencyP99Ms ?? "–"} ms · sautés ${s.skippedSteps ?? 0}`;
}

let lastPos = null;
function showPosition(step) {
  if (lastPos) document.querySelectorAll(`.cell[data-step="${lastPos}"]`).forEach((c) => c.classList.remove("now"));
  if (step) document.querySelectorAll(`.cell[data-step="${step}"]`).forEach((c) => c.classList.add("now"));
  lastPos = step;
}

function button(text, cls, fn) {
  const b = document.createElement("button");
  b.className = cls;
  b.textContent = text;
  b.onclick = fn;
  return b;
}
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

let toastTimer = null;
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 3500);
}

// ---------------------------------------------------------------- grid gestures
// tap = toggle · long press = target dialog · drag along a row = paint
let gesture = null;

function cellAt(x, y) {
  const el = document.elementFromPoint(x, y);
  return el && el.closest ? el.closest(".cell") : null;
}

$("grid").addEventListener("pointerdown", (ev) => {
  const c = ev.target.closest(".cell");
  if (!c || !state) return;
  ev.preventDefault();
  const track = +c.dataset.track;
  const step = +c.dataset.step;
  const st = state.tracks[track - 1].steps[step - 1];
  if (brushing) {
    gesture = { track, first: step, steps: new Set([step]), brush: true, moved: false, long: false, id: ev.pointerId };
    brushLocal(track, step);
    c.releasePointerCapture?.(ev.pointerId);
    return;
  }
  gesture = {
    track, first: step, steps: new Set([step]), paintTo: !st.active,
    moved: false, long: false, id: ev.pointerId,
    timer: setTimeout(() => { if (gesture && !gesture.moved) { gesture.long = true; openStepDialog(track, step); } }, LONG_PRESS_MS),
  };
  c.releasePointerCapture?.(ev.pointerId);
});

window.addEventListener("pointermove", (ev) => {
  if (!gesture || ev.pointerId !== gesture.id || gesture.long) return;
  const c = cellAt(ev.clientX, ev.clientY);
  if (!c || +c.dataset.track !== gesture.track) return;
  const s = +c.dataset.step;
  if (!gesture.steps.has(s)) {
    if (gesture.brush) { gesture.moved = true; gesture.steps.add(s); brushLocal(gesture.track, s); return; }
    if (!gesture.moved) { gesture.moved = true; clearTimeout(gesture.timer); paintLocal(gesture.track, gesture.first, gesture.paintTo); }
    gesture.steps.add(s);
    paintLocal(gesture.track, s, gesture.paintTo);
  }
});

function endGesture(ev) {
  if (!gesture || ev.pointerId !== gesture.id) return;
  const g = gesture;
  gesture = null;
  clearTimeout(g.timer);
  if (g.brush) {
    if (ev.type === "pointerup") send({ type: "resetSteps", track: g.track, steps: [...g.steps] });
    else render();                               // cancelled: drop the local preview
    return;
  }
  if (g.long) return;
  if (g.moved) {
    send({ type: "paint", track: g.track, steps: [...g.steps], active: g.paintTo });
  } else if (ev.type === "pointerup") {
    paintLocal(g.track, g.first, g.paintTo);
    send({ type: "setStep", track: g.track, step: g.first, active: g.paintTo });
  }
}
window.addEventListener("pointerup", endGesture);
window.addEventListener("pointercancel", endGesture);

// ---------------------------------------------------------------- brush "step par défaut"
let brushing = false;
function setBrush(on) {
  brushing = on;
  $("brush").classList.toggle("on", on);
  document.body.classList.toggle("brushing", on);
}
$("brush").addEventListener("click", () => setBrush(!brushing));

function brushLocal(track, step) {
  const tr = state.tracks[track - 1];
  const st = tr.steps[step - 1];
  if (st.active && !tr.defaultTarget) { toast(`${tr.name} : pas de cible par défaut`); return; }
  st.target = st.active ? { ...tr.defaultTarget } : null;
  const c = document.querySelector(`.cell[data-track="${track}"][data-step="${step}"]`);
  if (c) { c.classList.remove("custom"); c.classList.toggle("has-target", !!st.target); }
}

function paintLocal(track, step, active) {
  const st = state.tracks[track - 1].steps[step - 1];
  st.active = active;
  const c = document.querySelector(`.cell[data-track="${track}"][data-step="${step}"]`);
  if (c) c.classList.toggle("active", active);
}

// ---------------------------------------------------------------- dialogs
function fillExecSelect(sel, current) {
  sel.innerHTML = "";
  const list = [...(state.executors || [])];
  if (current && !list.some((e) => e.exec === current)) list.unshift({ exec: current, name: "(hors liste)" });
  if (!list.length) sel.append(new Option("Aucun executor trouvé (⟳)", ""));
  for (const e of list) sel.append(new Option(`${e.exec} — ${e.name}`, e.exec, false, e.exec === current));
}

function wireCue(actionSel, cueWrap) {
  const upd = () => { cueWrap.style.display = actionSel.value === "goto" ? "" : "none"; };
  actionSel.onchange = upd;
  upd();
}

function readTarget(execSel, actSel, cueInp) {
  if (!execSel.value) return null;
  const t = { exec: execSel.value, action: actSel.value };
  if (t.action === "goto") t.cue = parseFloat(cueInp.value || "1");
  return t;
}

function openStepDialog(track, step) {
  const tr = state.tracks[track - 1];
  const st = tr.steps[step - 1];
  const t = st.target || tr.defaultTarget || { exec: "", action: "go" };
  $("step-title").textContent = `${tr.name} · step ${step}`;
  fillExecSelect($("step-exec"), t.exec);
  $("step-action").value = t.action;
  $("step-cue").value = t.cue ?? 1;
  wireCue($("step-action"), $("step-cue-wrap"));
  const dlg = $("step-dlg");
  dlg.onclose = () => {
    if (dlg.returnValue === "apply") {
      const target = readTarget($("step-exec"), $("step-action"), $("step-cue"));
      if (target) send({ type: "setStep", track, step, active: true, target });
    } else if (dlg.returnValue === "clear") {
      send({ type: "clearStep", track, step });
    }
  };
  dlg.returnValue = "";
  dlg.showModal();
}

function openTrackDialog(track) {
  const tr = state.tracks[track - 1];
  const t = tr.defaultTarget || { exec: "", action: "go" };
  $("track-name").value = tr.name;
  fillExecSelect($("track-exec"), t.exec);
  $("track-action").value = t.action;
  $("track-cue").value = t.cue ?? 1;
  wireCue($("track-action"), $("track-cue-wrap"));
  const dlg = $("track-dlg");
  dlg.onclose = () => {
    if (dlg.returnValue !== "apply") return;
    send({
      type: "setTrack", track,
      name: $("track-name").value.trim() || tr.name,
      defaultTarget: readTarget($("track-exec"), $("track-action"), $("track-cue")),
    });
  };
  dlg.returnValue = "";
  dlg.showModal();
}

// ---------------------------------------------------------------- transport bar
$("play").onclick = () => send({ type: "transport", play: true });
$("stop").onclick = () => send({ type: "transport", play: false });
$("resync").addEventListener("pointerdown", (ev) => { ev.preventDefault(); send({ type: "resync" }); });
$("tap").addEventListener("pointerdown", (ev) => { ev.preventDefault(); send({ type: "tap" }); });
$("refresh").onclick = () => send({ type: "refreshExecutors" });

$("bpm").addEventListener("change", () => {
  const v = parseFloat($("bpm").value);
  if (v >= 20 && v <= 300) send({ type: "setBpm", bpm: v });
});
$("bpm").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("bpm").blur(); });

$("swing").addEventListener("input", () => {
  const v = +$("swing").value;
  $("swing-val").textContent = `${v}%`;
  send({ type: "setSwing", swing: v / 100 });
});

for (const [id, dir] of [["nudge-down", -1], ["nudge-up", 1]]) {
  const b = $(id);
  const on = (ev) => { ev.preventDefault(); b.classList.add("held"); send({ type: "nudge", dir, active: true }); };
  const off = () => { if (!b.classList.contains("held")) return; b.classList.remove("held"); send({ type: "nudge", dir, active: false }); };
  b.addEventListener("pointerdown", on);
  b.addEventListener("pointerup", off);
  b.addEventListener("pointerleave", off);
  b.addEventListener("pointercancel", off);
}

document.addEventListener("keydown", (ev) => {
  if (ev.target.tagName === "INPUT" || document.querySelector("dialog[open]")) return;
  if (ev.code === "Space") { ev.preventDefault(); send({ type: "transport", play: !state?.playing }); }
  if (ev.key === "r") send({ type: "resync" });
  if (ev.key === "t") send({ type: "tap" });
  if (ev.key === "b") setBrush(!brushing);
  if (ev.key === "Escape" && brushing) setBrush(false);
});

connect();
