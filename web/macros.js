"use strict";
// Macro editor: list the console's macros (pool 1), edit their lines in place.
// An edit sends only its own Assign (sqMacroSet -> sqMacroPatch, no re-read); adding or
// deleting lines re-reads the macro once, because the console renumbers its lines.

const $ = (id) => document.getElementById(id);
const COLS = ["cmd", "wait", "info", "disabled"];

let ws = null;
let macros = [];           // [{number, name, cues: line count}]
let cur = null;            // macro number shown
let lines = [];            // [{line, cmd, wait, info, disabled}]
const cache = new Map();   // macro -> lines (feeds the search)
let selected = new Set();  // line numbers
let anchor = null;
let selectAfterList = null;

// ---------------------------------------------------------------- connection
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { setConn(true); send({ type: "sqMacros" }); };
  ws.onclose = () => { setConn(false); setTimeout(connect, 1000); };
  ws.onmessage = (m) => onMessage(JSON.parse(m.data));
}
function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }
function setConn(ok, ctl) { $("conn").className = "dot" + (ok ? (ctl === false ? " half" : " ok") : ""); }

function onMessage(msg) {
  switch (msg.type) {
    case "state": setConn(true, msg.connection && msg.connection.control); break;
    case "sqMacros": {
      macros = msg.macros;
      renderList();
      const want = msg.select ?? selectAfterList ?? (cur ?? (+(location.hash.match(/macro=(\d+)/) || [])[1] || +localStorage.getItem("mc.macro") || null));
      selectAfterList = null;
      if (want && macros.some((m) => m.number === want)) openMacro(want, true);
      else if (cur && !macros.some((m) => m.number === cur)) closeMacro();
      break;
    }
    case "sqMacroLines": {
      cache.set(msg.macro, msg.lines);
      const m = macros.find((x) => x.number === msg.macro);
      if (m) { m.cues = msg.lines.length; renderList(); }
      if (msg.macro === cur) {
        const max = msg.lines.length;
        selected = new Set([...selected].filter((n) => n <= max));
        lines = msg.lines;
        renderTable();
      }
      break;
    }
    case "sqMacroPatch": applyPatch(msg); break;
    case "sqMacroName": {
      const m = macros.find((x) => x.number === msg.macro);
      if (m) m.name = msg.name;
      renderList();
      if (msg.macro === cur) { $("macroName").value = msg.name; $("macroName").classList.remove("pending"); }
      break;
    }
    case "sqMacroWent": toast(`Go Macro ${msg.macro}`, true); break;
    case "error":
      if (String(msg.for || "").startsWith("sqMacro")) {
        toast(msg.message);
        if (msg.for === "sqMacroLabel") showName();
        else if (cur != null) send({ type: "sqMacroLines", macro: cur });   // put back the truth
      }
      break;
  }
}

// ---------------------------------------------------------------- macro list
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function renderList() {
  const q = $("search").value.trim().toLowerCase();
  const box = $("macroList");
  box.textContent = "";
  for (const m of macros) {
    if (q && !(`${m.number} ${m.name}`.toLowerCase().includes(q) ||
               (cache.get(m.number) || []).some((l) => `${l.cmd} ${l.info}`.toLowerCase().includes(q)))) continue;
    const d = el("div", "seq-item" + (m.number === cur ? " on" : ""));
    d.append(el("span", "n", String(m.number)), el("span", "nm", m.name),
             el("span", "meta", `${m.cues} ligne${m.cues > 1 ? "s" : ""}`));
    d.onclick = () => openMacro(m.number);
    box.append(d);
  }
}

function openMacro(n, keepSel) {
  if (n !== cur || !keepSel) { selected = new Set(); anchor = null; }
  cur = n;
  localStorage.setItem("mc.macro", String(n));
  history.replaceState(null, "", `#macro=${n}`);
  $("macroTitle").textContent = `Macro ${n}`;
  showName();
  $("goMacro").disabled = false;
  $("addRow").hidden = false;
  renderList();
  lines = cache.get(n) || [];
  renderTable();
  send({ type: "sqMacroLines", macro: n });
}

function closeMacro() {
  cur = null; lines = []; selected = new Set();
  $("macroTitle").textContent = "Choisis une macro";
  $("macroName").hidden = true;
  $("goMacro").disabled = true;
  $("addRow").hidden = true;
  renderTable();
}

function showName() {
  const m = macros.find((x) => x.number === cur);
  const inp = $("macroName");
  inp.hidden = cur == null;
  inp.value = m ? m.name : "";
  inp.classList.remove("pending");
}

$("macroName").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") { ev.preventDefault(); ev.target.blur(); }
  if (ev.key === "Escape") { showName(); ev.target.blur(); }
});
$("macroName").addEventListener("change", (ev) => {
  const name = ev.target.value.trim();
  const m = macros.find((x) => x.number === cur);
  if (!m || name === m.name) return;
  if (!name) { showName(); return; }
  ev.target.classList.add("pending");
  send({ type: "sqMacroLabel", macro: cur, name });
});

// ---------------------------------------------------------------- line table
function renderTable() {
  const body = $("lineBody");
  const focus = document.activeElement;
  const fKey = focus && focus.dataset && focus.dataset.f ? [focus.dataset.line, focus.dataset.f] : null;
  body.textContent = "";
  for (const l of lines) {
    const tr = el("tr", selected.has(l.line) ? "sel" : "");
    tr.dataset.line = l.line;
    const num = el("td", "c-num", String(l.line));
    num.onclick = (ev) => clickNum(ev, l.line);
    tr.append(num);
    for (const f of COLS) {
      const td = el("td", f === "cmd" ? "f-cmd" : f === "info" ? "f-info" : f === "disabled" ? "f-off" : "");
      const inp = document.createElement("input");
      inp.dataset.f = f;
      inp.dataset.line = l.line;
      if (f === "disabled") {
        inp.type = "checkbox";
        inp.checked = !!l.disabled;
        inp.onchange = () => commit(inp);
      } else {
        inp.value = l[f] ?? "";
        inp.spellcheck = false;
        inp.autocomplete = "off";
        if (f === "wait") inp.setAttribute("list", "waits");
        inp.onkeydown = (ev) => keyIn(ev, inp);
        inp.onchange = () => commit(inp);
      }
      td.append(inp);
      tr.append(td);
    }
    body.append(tr);
  }
  if (fKey) {
    const again = body.querySelector(`input[data-line="${fKey[0]}"][data-f="${fKey[1]}"]`);
    if (again) again.focus();
  }
  $("delLines").disabled = !selected.size;
}

function lineOf(n) { return lines.find((l) => l.line === n); }

function targets(n) { return selected.has(n) && selected.size > 1 ? [...selected].sort((a, b) => a - b) : [n]; }

function commit(inp) {
  if (inp.dataset.sent) return;
  const n = +inp.dataset.line, f = inp.dataset.f;
  const l = lineOf(n);
  if (!l) return;
  const value = f === "disabled" ? inp.checked : inp.value.trim();
  if (f !== "disabled" && value === String(l[f] ?? "")) return;
  const which = targets(n);
  for (const x of which) {
    const c = document.querySelector(`input[data-line="${x}"][data-f="${f}"]`);
    if (c) { c.closest("td").classList.add("pending"); if (c !== inp) { if (f === "disabled") c.checked = value; else c.value = value; } }
  }
  inp.dataset.sent = "1";
  setTimeout(() => { delete inp.dataset.sent; }, 300);
  send({ type: "sqMacroSet", macro: cur, lines: which, field: f, value });
}

function applyPatch(msg) {
  const src = cache.get(msg.macro);
  for (const n of msg.lines) {
    const l = src && src.find((x) => x.line === n);
    if (l) l[msg.field] = msg.value;
    if (msg.macro !== cur) continue;
    const inp = document.querySelector(`input[data-line="${n}"][data-f="${msg.field}"]`);
    if (!inp) continue;
    if (msg.field === "disabled") inp.checked = !!msg.value;
    else if (inp.value !== String(msg.value)) inp.value = msg.value;
    const td = inp.closest("td");
    td.classList.remove("pending", "flash");
    void td.offsetWidth;
    td.classList.add("flash");
  }
}

function keyIn(ev, inp) {
  const n = +inp.dataset.line, f = inp.dataset.f;
  if (ev.key === "Escape") {
    const l = lineOf(n);
    inp.value = l ? (l[f] ?? "") : "";
    inp.blur();
  } else if (ev.key === "Enter") {
    ev.preventDefault();
    commit(inp);
    const i = lines.findIndex((l) => l.line === n);
    const next = lines[i + 1];
    const to = next ? document.querySelector(`input[data-line="${next.line}"][data-f="${f}"]`) : (f === "cmd" ? $("newLine") : null);
    if (to) { to.focus(); to.select?.(); } else inp.blur();
  }
}

function clickNum(ev, n) {
  const idx = lines.findIndex((l) => l.line === n);
  if (ev.shiftKey && anchor != null) {
    const [a, b] = [Math.min(anchor, idx), Math.max(anchor, idx)];
    if (!ev.ctrlKey && !ev.metaKey) selected = new Set();
    for (let i = a; i <= b; i++) selected.add(lines[i].line);
  } else if (ev.ctrlKey || ev.metaKey) {
    if (selected.has(n)) selected.delete(n); else selected.add(n);
    anchor = idx;
  } else {
    selected = selected.has(n) && selected.size === 1 ? new Set() : new Set([n]);
    anchor = idx;
  }
  renderTable();
}

// ---------------------------------------------------------------- add / delete / go
$("newLine").addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") { ev.target.value = ""; ev.target.blur(); return; }
  if (ev.key !== "Enter" || cur == null) return;
  ev.preventDefault();
  const after = lines.length ? Math.max(...lines.map((l) => l.line)) : 0;
  send({ type: "sqMacroAdd", macro: cur, after, cmd: ev.target.value.trim() });
  ev.target.value = "";
});

function askDelete() {
  if (cur == null || !selected.size) return;
  const which = [...selected].sort((a, b) => a - b);
  const what = which.length > 1 ? `les lignes ${which.join(", ")}` : `la ligne ${which[0]}`;
  if (!confirm(`Supprimer ${what} de la macro ${cur} ?\nLes lignes suivantes seront renumérotées. (Pas d'Oops dans l'app.)`)) return;
  selected = new Set();
  send({ type: "sqMacroDelete", macro: cur, lines: which });
}
$("delLines").onclick = askDelete;
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Delete" && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) askDelete();
});

$("goMacro").onclick = () => { if (cur != null) send({ type: "sqMacroGo", macro: cur }); };

$("newMacro").onclick = () => {
  const used = new Set(macros.map((m) => m.number));
  let n = 1;
  while (used.has(n)) n++;
  const name = prompt(`Nom de la nouvelle macro ${n} :`, "Macro");
  if (name === null) return;
  send({ type: "sqMacroCreate", macro: n, name: name.trim() || "Macro" });
};

$("refresh").onclick = () => send({ type: "sqMacros" });
$("search").addEventListener("input", renderList);

// ---------------------------------------------------------------- toast
let toastTimer = null;
function toast(text, ok) {
  const t = $("toast");
  t.textContent = text;
  t.className = "toast show" + (ok ? " ok" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = "toast"; }, ok ? 1200 : 4000);
}

connect();
