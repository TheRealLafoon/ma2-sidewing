"use strict";
// Sequence editor: list the console's sequences, edit cue fields in place (no pop-up),
// and build commands from templates with dropdowns fed by the console's content.
// Every edit is one sqSet; the server applies it with Assign/Label and answers with the
// re-read sequence (sqCues), which is the only source of truth shown here.

const $ = (id) => document.getElementById(id);

const FIELDS = [
  { f: "name", cls: "f-name" },
  { f: "trig", sel: "trigs" },
  { f: "trigtime" },
  { f: "fade" },
  { f: "delay" },
  { f: "outfade", ph: "In" },
  { f: "outdelay", ph: "In" },
  { f: "snap" },
  { f: "cmddelay" },
  { f: "cmd", cls: "f-cmd" },
  { f: "info", cls: "f-info" },
  { f: "mode", sel: "modes" },
];

let ws = null;
let lists = { trigs: [], modes: [] };
let sequences = [];        // [{number, name, cues}]
let executors = [];        // [{exec, name, sequence}]
let macros = [];           // [{number, name}]
let templates = [];        // [{name, cmd}]
let curSeq = null;
let cues = [];             // cues of curSeq
const cueCache = new Map(); // seq -> cues (also feeds the builder's cue dropdowns)
const asked = new Set();    // sequences whose cues were requested for the builder
let selected = new Set();   // cue numbers
let anchor = null;          // index for shift-click ranges
let params = {};            // builder values by placeholder name
let dirtySeqs = new Set();  // sequences changed elsewhere since they were read
let dirtyAll = false;       // a change we could not attribute
let dirtyLists = false;     // sequence list / executor assignment may differ
let lastDirtyCmd = "";
let followTimer = null;
let pending = null;         // {seqs:Set, lists, all}: changed in a MA pop-up/editor that was
                            // still open when it echoed: re-read when the user comes back
let undo = null;            // {seq, cues} the server can still Oops
const removed = new Map();  // "seq" -> rows removed by the last delete (put back on Oops)

// ---------------------------------------------------------------- connection
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { setConn(true); send({ type: "sqInit" }); };
  ws.onclose = () => { setConn(false); setTimeout(connect, 1000); };
  ws.onmessage = (m) => onMessage(JSON.parse(m.data));
}
function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }
function setConn(ok, ctl) { $("conn").className = "dot" + (ok ? (ctl === false ? " half" : " ok") : ""); }

function onMessage(msg) {
  switch (msg.type) {
    case "state": setConn(true, msg.connection && msg.connection.control); break;
    case "connection":
      setConn(true, msg.control);
      if (msg.control) send({ type: "sqInit" });
      break;
    case "sqInit":
      sequences = msg.sequences; executors = msg.executors; macros = msg.macros;
      dirtyLists = false; dirtyAll = false;
      dirtySeqs = new Set(pending ? pending.seqs : []); paintDirty();
      setUndo(msg.undo);
      templates = msg.templates; lists = { trigs: msg.trigs, modes: msg.modes };
      renderSeqList();
      fillTemplates();
      {
        const want = Number(new URLSearchParams(location.hash.slice(1)).get("seq")) ||
                     Number(localStorage.getItem("sq.seq")) || null;
        if (want && sequences.some((s) => s.number === want)) openSeq(want, true);
        else if (curSeq) openSeq(curSeq, true);
      }
      break;
    case "sqCues":
      cueCache.set(msg.seq, msg.cues);
      if (!(pending && pending.seqs.has(msg.seq)) && dirtySeqs.delete(msg.seq)) paintDirty();
      if (msg.seq === curSeq) {
        updateTable(msg.cues);
        const s = sequences.find((x) => x.number === msg.seq);
        if (s && s.cues !== msg.cues.length) { s.cues = msg.cues.length; renderSeqList(); }
      }
      renderParams();
      break;
    case "sqPatch": applyPatch(msg); break;
    case "sqUndo": setUndo(msg.available); break;
    case "sqDirty": onDirty(msg); break;
    case "sqActivity": backInApp(); break;   // the console moved on: its pop-up is closed
    case "sqRestored": {
      const back = removed.get(msg.seq) || [];
      removed.delete(msg.seq);
      setUndo(null);
      toast(`Oops : ${msg.what}`, true);
      if (back.length !== msg.cues.length || !cueCache.has(msg.seq)) {
        cueCache.delete(msg.seq);
        if (msg.seq === curSeq) send({ type: "sqCues", seq: msg.seq });
        break;
      }
      const list = [...cueCache.get(msg.seq), ...back].sort((a, b) => Number(a.number) - Number(b.number));
      cueCache.set(msg.seq, list);
      const sq = sequences.find((x) => x.number === msg.seq);
      if (sq) sq.cues = list.length;
      renderSeqList();
      if (msg.seq === curSeq) renderTable(list);
      renderParams();
      break;
    }
    case "sqDeleted": {
      const gone = new Set(msg.cues);
      removed.set(msg.seq, (cueCache.get(msg.seq) || []).filter((c) => gone.has(c.number)));
      setUndo(msg.undo);
      const list = (cueCache.get(msg.seq) || []).filter((c) => !gone.has(c.number));
      cueCache.set(msg.seq, list);
      const sq = sequences.find((x) => x.number === msg.seq);
      if (sq) sq.cues = list.length;
      renderSeqList();
      if (msg.seq === curSeq) {
        for (const n of gone) selected.delete(n);
        anchor = null;
        renderTable(list);
      }
      renderParams();
      toast(`${msg.cues.length} cue${msg.cues.length > 1 ? "s" : ""} supprimée${msg.cues.length > 1 ? "s" : ""}`, true);
      break;
    }
    case "sqSeqName": {
      const sq = sequences.find((x) => x.number === msg.seq);
      if (sq) {
        // an executor shows its sequence's name unless it was labelled itself
        for (const e of executors) if (e.sequence === msg.seq && e.name === sq.name) e.name = msg.name;
        sq.name = msg.name;
      }
      renderSeqList();
      if (msg.seq === curSeq) showSeqName();
      renderParams();
      break;
    }
    case "sqRun": logLines(msg.cmd, msg.lines); break;
    case "error":
      toast(msg.message);
      // no re-read (it would flood the console's command line): put back what we had
      if (msg.for === "sqLabel") showSeqName(true);
      if (msg.for === "sqSet") revertPending();
      break;
  }
}

// ---------------------------------------------------------------- sequence list
function execsOf(seq) { return executors.filter((e) => e.sequence === seq).map((e) => e.exec); }

function renderSeqList() {
  const q = $("search").value.trim().toLowerCase();
  const box = $("seqList");
  box.textContent = "";
  for (const s of sequences) {
    if (q && !(`${s.number} ${s.name}`.toLowerCase().includes(q) ||
               (cueCache.get(s.number) || []).some((c) => cueMatches(c, q)))) continue;
    const d = document.createElement("div");
    d.className = "seq-item" + (s.number === curSeq ? " on" : "");
    const n = el("span", "n", String(s.number));
    const nm = el("span", "nm" + (dirtySeqs.has(s.number) ? " dirty" : ""), s.name);
    const meta = el("span", "meta", `${s.cues} cue${s.cues > 1 ? "s" : ""}`);
    const ex = execsOf(s.number);
    if (ex.length) meta.prepend(el("span", "ex", ex.join(" ") + "  "));
    d.append(n, nm, meta);
    d.title = ex.length ? `Executor ${ex.join(", ")}` : "Pas sur un executor";
    d.onclick = () => openSeq(s.number);
    box.append(d);
  }
}

function openSeq(n, keepSel) {
  if (n !== curSeq || !keepSel) { selected = new Set(); anchor = null; }
  curSeq = n;
  localStorage.setItem("sq.seq", String(n));
  history.replaceState(null, "", `#seq=${n}`);
  $("seqTitle").textContent = `Sequence ${n}`;
  showSeqName(true);
  renderSeqList();
  if (cueCache.has(n)) renderTable(cueCache.get(n));
  else { $("cueBody").textContent = ""; }
  send({ type: "sqCues", seq: n });
  // the builder follows the open sequence
  if ("seq" in params) params.seq = String(n);
  const ex = execsOf(n);
  if ("exec" in params && ex.length) params.exec = ex[0];
  renderParams();
}

function showSeqName(force) {
  const inp = $("seqName");
  const s = sequences.find((x) => x.number === curSeq);
  inp.hidden = !s;
  if (!s) return;
  inp.classList.remove("pending");
  if (force || document.activeElement !== inp) inp.value = s.name;
  inp.dataset.orig = s.name;
}

function commitSeqName() {
  const inp = $("seqName");
  const name = inp.value.trim();
  if (!curSeq || name === inp.dataset.orig) return;
  if (!name) { inp.value = inp.dataset.orig; toast("Le nom ne peut pas être vide"); return; }
  inp.classList.add("pending");
  inp.dataset.orig = name;      // the blur after Enter must not send it twice
  send({ type: "sqLabel", seq: curSeq, name });
}

// ---------------------------------------------------------------- cue table
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function cueMatches(c, q) {
  return [c.number, c.name, c.cmd, c.info].some((v) => String(v || "").toLowerCase().includes(q));
}

function renderTable(list) {
  cues = list;
  const body = $("cueBody");
  body.textContent = "";
  list.forEach((c, i) => {
    const tr = el("tr");
    tr.dataset.num = c.number;
    const num = el("td", "c-num", c.number);
    num.onclick = (ev) => clickSelect(i, ev);
    tr.append(num);
    for (const def of FIELDS) {
      const td = el("td", def.cls || "");
      let input;
      if (def.sel) {
        input = el("select");
        const opts = [...lists[def.sel]];
        if (c[def.f] && !opts.includes(c[def.f])) opts.push(c[def.f]);
        for (const o of opts) input.append(new Option(o, o));
        input.addEventListener("change", () => commit(input));
      } else {
        input = el("input");
        input.spellcheck = false;
        input.autocomplete = "off";
        if (def.ph) input.placeholder = def.ph;
        input.addEventListener("change", () => commit(input));
        input.addEventListener("keydown", (ev) => onKey(ev, input, i, def.f));
      }
      input.value = c[def.f] ?? "";
      input.dataset.orig = input.value;
      input.dataset.f = def.f;
      input.dataset.num = c.number;
      td.append(input);
      tr.append(td);
    }
    tr.append(el("td", "ro", c.mib));
    body.append(tr);
  });
  paintSelection();
  applyFilter();
}

// In-place refresh when the cue list is unchanged: keeps focus and what is being typed.
function updateTable(list) {
  const same = list.length === cues.length && list.every((c, i) => c.number === cues[i].number);
  if (!same) { renderTable(list); return; }
  cues = list;
  const active = document.activeElement;
  for (const input of $("cueBody").querySelectorAll("input, select")) {
    const c = list.find((x) => x.number === input.dataset.num);
    const v = c ? (c[input.dataset.f] ?? "") : "";
    const td = input.parentElement;
    const changed = v !== input.dataset.orig;
    // keep what the user is typing in the focused cell, unless that cell was just sent
    const typing = input === active && input.value !== input.dataset.orig && !td.classList.contains("pending");
    if (input.tagName === "SELECT" && v && ![...input.options].some((o) => o.value === v)) {
      input.append(new Option(v, v));
    }
    if (!typing && input.value !== v) {
      // rewriting the focused cell would drop its text selection (Enter selects the next one)
      const all = input === active && input.tagName === "INPUT" &&
                  input.selectionStart === 0 && input.selectionEnd === input.value.length;
      input.value = v;
      if (all) input.select();
    }
    input.dataset.orig = v;
    delete input.dataset.sent;
    td.classList.remove("pending", "err");
    if (changed) { td.classList.remove("flash"); void td.offsetWidth; td.classList.add("flash"); }
  }
  applyFilter();
}

// The console accepted an edit: show it without re-reading the sequence.
function applyPatch(msg) {
  const list = cueCache.get(msg.seq);
  if (list) for (const c of list) if (msg.cues.includes(c.number)) c[msg.field] = msg.value;
  if (msg.seq !== curSeq) return;
  const active = document.activeElement;
  for (const n of msg.cues) {
    const input = $("cueBody").querySelector(`tr[data-num="${CSS.escape(n)}"] [data-f="${msg.field}"]`);
    if (!input) continue;
    const td = input.parentElement;
    const typing = input === active && input.value !== input.dataset.orig && !td.classList.contains("pending");
    if (!typing && input.value !== msg.value) {
      const all = input === active && input.tagName === "INPUT" &&
                  input.selectionStart === 0 && input.selectionEnd === input.value.length;
      if (input.tagName === "SELECT" && ![...input.options].some((o) => o.value === msg.value)) {
        input.append(new Option(msg.value, msg.value));
      }
      input.value = msg.value;
      if (all) input.select();
    }
    input.dataset.orig = msg.value;
    delete input.dataset.sent;
    td.classList.remove("pending", "err");
    td.classList.remove("flash"); void td.offsetWidth; td.classList.add("flash");
  }
  applyFilter();
}

function revertPending() {
  for (const td of $("cueBody").querySelectorAll("td.pending")) {
    const input = td.querySelector("input, select");
    input.value = input.dataset.orig;
    delete input.dataset.sent;
    td.classList.remove("pending");
    td.classList.add("err");
  }
}

function onKey(ev, input, i, f) {
  if (ev.key === "Enter") {
    ev.preventDefault();
    commit(input);
    const rows = [...$("cueBody").rows];
    const next = rows.slice(i + 1).find((r) => !r.classList.contains("hidden"));
    const target = next && next.querySelector(`[data-f="${f}"]`);
    if (target) { target.focus(); target.select && target.select(); } else input.blur();
  } else if (ev.key === "Escape") {
    input.value = input.dataset.orig;
    input.blur();
  }
}

function targetsFor(num) {
  if (selected.size > 1 && selected.has(num)) {
    return cues.map((c) => c.number).filter((n) => selected.has(n));
  }
  return [num];
}

function commit(input) {
  const value = input.value.trim();
  // Enter commits, then the blur that follows fires "change" again: send once
  if (value === input.dataset.orig || value === input.dataset.sent) return;
  const f = input.dataset.f;
  const nums = targetsFor(input.dataset.num);
  // show the value in every targeted cell until the console's answer arrives
  for (const n of nums) {
    const cell = $("cueBody").querySelector(`tr[data-num="${CSS.escape(n)}"] [data-f="${f}"]`);
    if (!cell) continue;
    if (cell !== input) cell.value = value;
    cell.dataset.sent = value;
    cell.parentElement.classList.add("pending");
  }
  send({ type: "sqSet", seq: curSeq, cues: nums, field: f, value });
}

function clickSelect(i, ev) {
  const n = cues[i].number;
  if (ev.shiftKey && anchor != null) {
    const [a, b] = [Math.min(anchor, i), Math.max(anchor, i)];
    if (!(ev.ctrlKey || ev.metaKey)) selected = new Set();
    for (let k = a; k <= b; k++) selected.add(cues[k].number);
  } else if (ev.ctrlKey || ev.metaKey) {
    if (selected.has(n)) selected.delete(n); else selected.add(n);
    anchor = i;
  } else {
    selected = selected.size === 1 && selected.has(n) ? new Set() : new Set([n]);
    anchor = i;
  }
  paintSelection();
  renderParams();
}

function paintSelection() {
  for (const tr of $("cueBody").rows) tr.classList.toggle("sel", selected.has(tr.dataset.num));
  $("delCues").disabled = !selected.size;
  $("selInfo").textContent = selected.size ? `${selected.size} cue${selected.size > 1 ? "s" : ""} sélectionnée${selected.size > 1 ? "s" : ""}` : "";
}

function applyFilter() {
  const q = $("search").value.trim().toLowerCase();
  [...$("cueBody").rows].forEach((tr, i) => {
    tr.classList.toggle("hidden", !!q && !!cues[i] && !cueMatches(cues[i], q));
  });
}

// ---------------------------------------------------------------- command builder
const PH_RE = /\{(\w+)\}/g;

function fillTemplates() {
  const sel = $("tpl");
  const keep = sel.value;
  sel.textContent = "";
  templates.forEach((t, i) => sel.append(new Option(t.name, String(i))));
  if (keep && Number(keep) < templates.length) sel.value = keep;
  setTemplate();
}

function placeholders(cmd) { return [...new Set([...cmd.matchAll(PH_RE)].map((m) => m[1]))]; }

function setTemplate() {
  const t = templates[Number($("tpl").value)];
  if (!t) return;
  const next = {};
  for (const p of placeholders(t.cmd)) next[p] = params[p] ?? defaultFor(p);
  params = next;
  renderParams();
}

function kindOf(p) { return ["exec", "seq", "cue", "macro"].includes(p) ? p : "text"; }

function defaultFor(p) {
  const k = kindOf(p);
  if (k === "seq") return curSeq ? String(curSeq) : (sequences[0] ? String(sequences[0].number) : "");
  if (k === "exec") {
    const ex = curSeq ? execsOf(curSeq) : [];
    return ex[0] || (executors[0] ? executors[0].exec : "");
  }
  if (k === "macro") return macros[0] ? String(macros[0].number) : "";
  return "";
}

// the sequence whose cues fill the {cue} dropdown
function cueSource() {
  if ("exec" in params) {
    const e = executors.find((x) => x.exec === params.exec);
    return e ? e.sequence : null;
  }
  if ("seq" in params) return Number(params.seq) || null;
  return curSeq;
}

function renderParams() {
  const box = $("params");
  const focused = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset.p : null;
  box.textContent = "";
  for (const p of Object.keys(params)) {
    const k = kindOf(p);
    const lab = el("label", "lbl", p);
    let input;
    if (k === "text") {
      input = el("input", "txt");
      input.value = params[p];
      input.addEventListener("input", () => { params[p] = input.value; updateCmd(); });
    } else {
      input = el("select", "sel");
      for (const [v, label] of optionsFor(k)) input.append(new Option(label, v));
      if (params[p] && ![...input.options].some((o) => o.value === params[p])) {
        input.append(new Option(params[p], params[p]));
      }
      if (!params[p] && input.options.length) params[p] = input.options[0].value;
      input.value = params[p];
      input.addEventListener("change", () => {
        params[p] = input.value;
        if (p === "exec" || p === "seq") { if ("cue" in params) params.cue = ""; renderParams(); }
        else updateCmd();
      });
    }
    input.dataset.p = p;
    lab.htmlFor = input.id = `p-${p}`;
    box.append(lab, input);
  }
  if (focused) { const f = box.querySelector(`[data-p="${focused}"]`); if (f) f.focus(); }
  updateCmd();
}

function optionsFor(k) {
  if (k === "exec") {
    return executors.map((e) => [e.exec, `${e.exec}  ${e.name}${e.sequence ? ` (Seq ${e.sequence})` : ""}`]);
  }
  if (k === "seq") return sequences.map((s) => [String(s.number), `${s.number}  ${s.name}`]);
  if (k === "macro") return macros.map((m) => [String(m.number), `${m.number}  ${m.name}`]);
  if (k === "cue") {
    const src = cueSource();
    if (src == null) return [];
    const list = cueCache.get(src);
    if (!list) {
      if (!asked.has(src)) { asked.add(src); send({ type: "sqCues", seq: src, purpose: "builder" }); }
      return [];
    }
    // the selected cue of the open sequence comes first when it is the same sequence
    const opts = list.map((c) => [c.number, `${c.number}${c.name ? "  " + c.name : ""}`]);
    if (src === curSeq && selected.size === 1) {
      const n = [...selected][0];
      const i = opts.findIndex((o) => o[0] === n);
      if (i > 0) opts.unshift(...opts.splice(i, 1));
    }
    return opts;
  }
  return [];
}

function updateCmd() {
  const t = templates[Number($("tpl").value)];
  if (!t) return;
  $("cmdLine").value = t.cmd.replace(PH_RE, (_m, p) => params[p] || `{${p}}`);
}

function logLines(cmd, lines) {
  const log = $("log");
  const text = `> ${cmd}\n` + (lines.length ? lines.join("\n") + "\n" : "");
  log.textContent = text + log.textContent;
  const err = lines.find((l) => l.startsWith("Error #")) || lines.find((l) => l.startsWith("Error"));
  if (err) toast(err);
}

function runCmd() {
  const cmd = $("cmdLine").value.trim();
  if (!cmd) return;
  if (/\{\w+\}/.test(cmd)) { toast("Il reste des champs à remplir"); return; }
  send({ type: "sqRun", cmd });
}

async function copyCmd() {
  const v = $("cmdLine").value;
  try { await navigator.clipboard.writeText(v); }
  catch { $("cmdLine").select(); document.execCommand("copy"); }
  toast("Copié", true);
}

function toCueCmd() {
  const cmd = $("cmdLine").value.trim();
  if (!curSeq || !selected.size) { toast("Sélectionne d'abord des cues (clic sur le n°)"); return; }
  if (/\{\w+\}/.test(cmd)) { toast("Il reste des champs à remplir"); return; }
  const nums = cues.map((c) => c.number).filter((n) => selected.has(n));
  send({ type: "sqSet", seq: curSeq, cues: nums, field: "cmd", value: cmd });
}

// ---------------------------------------------------------------- misc
let toastTimer = null;
function toast(text, ok) {
  const t = $("toast");
  t.textContent = text;
  t.className = "toast show" + (ok ? " ok" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = "toast"; }, ok ? 1200 : 4000);
}

// The console signalled a change made elsewhere (GUI, another Telnet client). Its echo
// rarely says what changed (a GUI rename echoes a bare "Label Sequence 9998", cue sheet
// edits echo nothing but "Edit Executor x"), so it only flags; "Suivi auto" re-reads.
function onDirty(msg) {
  lastDirtyCmd = msg.cmd;
  if (msg.all) dirtyAll = true;
  if (msg.lists) dirtyLists = true;
  for (const n of msg.seqs) { dirtySeqs.add(n); if (n !== curSeq) cueCache.delete(n); }
  if (msg.all) for (const k of [...cueCache.keys()]) if (k !== curSeq) cueCache.delete(k);
  asked.clear();
  paintDirty();
  if (msg.pending) {
    pending = pending || { seqs: new Set(), lists: false, all: false };
    for (const n of msg.seqs) pending.seqs.add(n);
    pending.lists ||= msg.lists;
    pending.all ||= msg.all;
  }
  if ($("follow").checked && !msg.pending) {      // pending: read when back in the app
    clearTimeout(followTimer);
    followTimer = setTimeout(followRefresh, 800);   // a GUI action often echoes 2-3 lines
  }
}

// The MA pop-up or editor that echoed an "open" command is most likely closed now: the
// console ran another command (sqActivity; a MA input pop-up is modal), or, on onPC,
// the user came back to the app (window focus, tab visible, mouse over the page).
function backInApp() {
  if (!pending || !$("follow").checked) return;
  const p = pending;
  pending = null;
  if (p.lists || p.all) { send({ type: "sqInit" }); return; }
  for (const n of p.seqs) { if (n !== curSeq) { cueCache.delete(n); dirtySeqs.add(n); } }
  if (curSeq && p.seqs.has(curSeq)) send({ type: "sqCues", seq: curSeq });
  paintDirty();
}
window.addEventListener("focus", backInApp);
document.addEventListener("visibilitychange", () => { if (!document.hidden) backInApp(); });
document.addEventListener("pointermove", () => { if (pending) backInApp(); });

function followRefresh() {
  if (pending) { backInApp(); if (!dirtyLists && !dirtyAll) return; }
  if (dirtyLists || dirtyAll) { send({ type: "sqInit" }); return; }   // reopens curSeq too
  if (curSeq && dirtySeqs.has(curSeq)) send({ type: "sqCues", seq: curSeq });
}

function paintDirty() {
  const r = $("refresh");
  const dirty = dirtyAll || dirtyLists || dirtySeqs.size > 0;
  r.classList.toggle("dirty", dirty);
  r.title = dirty ? `Modifié ailleurs (${lastDirtyCmd}) : relire la console` : "Relire la console";
  renderSeqList();
}

$("follow").checked = localStorage.getItem("sq.follow") === "1";
$("follow").onchange = () => {
  localStorage.setItem("sq.follow", $("follow").checked ? "1" : "0");
  if ($("follow").checked && (dirtyAll || dirtyLists || dirtySeqs.size)) followRefresh();
};

function setUndo(u) {
  undo = u || null;
  const b = $("oops");
  b.disabled = !undo;
  b.title = undo
    ? `Remettre ${undo.cues.length > 1 ? "les cues" : "la cue"} ${undo.cues.join(", ")} de la séquence ${undo.seq}`
    : "Annuler la dernière suppression faite par l'app (possible tant que l'app n'a rien envoyé d'autre)";
}
$("oops").onclick = () => { if (undo) send({ type: "sqOops" }); };

function askDelete() {
  if (!curSeq || !selected.size) return;
  const nums = cues.map((c) => c.number).filter((n) => selected.has(n));
  $("delTitle").textContent = `Supprimer ${nums.length > 1 ? "les cues" : "la cue"} ${nums.join(", ")} de la séquence ${curSeq} ?`;
  const dlg = $("delDlg");
  dlg.returnValue = "cancel";
  dlg.onclose = () => {
    if (dlg.returnValue === "normal" || dlg.returnValue === "cueonly") {
      send({ type: "sqDelete", seq: curSeq, cues: nums, cueOnly: dlg.returnValue === "cueonly" });
    }
  };
  dlg.showModal();
}
$("delCues").onclick = askDelete;
document.addEventListener("keydown", (ev) => {
  const t = ev.target;
  if (ev.key === "Delete" && !(t instanceof HTMLInputElement || t instanceof HTMLSelectElement) && !$("delDlg").open) {
    askDelete();
  }
});

$("seqName").addEventListener("change", commitSeqName);
$("seqName").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") { ev.preventDefault(); commitSeqName(); ev.target.blur(); }
  else if (ev.key === "Escape") { const s = sequences.find((x) => x.number === curSeq); ev.target.value = s ? s.name : ""; ev.target.blur(); }
});
$("search").addEventListener("input", () => { renderSeqList(); applyFilter(); });
$("refresh").onclick = () => {
  pending = null;
  cueCache.clear(); asked.clear(); send({ type: "sqInit" }); };
$("tpl").onchange = setTemplate;
$("runCmd").onclick = runCmd;
$("copyCmd").onclick = copyCmd;
$("toCmd").onclick = toCueCmd;
$("cmdLine").addEventListener("keydown", (ev) => { if (ev.key === "Enter") runCmd(); });

connect();
