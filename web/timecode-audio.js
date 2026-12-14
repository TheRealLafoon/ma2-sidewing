"use strict";
// Reference audio track of the timecode editor (loaded after timecode.js, shares its globals).
// The console never sees it: it only helps placing events.
//   grey marker   = suggested transient (computed, never stored)
//   yellow marker = kept marker (doc.audio.markers, seconds from the start of the file);
//                   draws a guide across all tracks, and events/points snap to it.

const AUDIO_H = 110;         // must match .lane.audio / .thead.audio height
const AUDIO_TOP = 14;        // marker band above the waveform
const HIT_PX = 6;            // click tolerance around a marker
const MAGNET_PX = 8;         // snap distance of events to yellow markers
const FLUX_LAG = 728;       // samples between a flux frame's start and the transient it reports (calibrated)

const audio = { name: null, data: null, buffer: null, error: null, onsets: [], onsetsKey: "" };
let audioCanvas = null;
let audioGrid = [];

// ---------------------------------------------------------------- loading / analysis
function ensureAudio() {
  const name = doc.audio.name;
  if (audio.name === name) return;
  const req = fetch(`/tc/audio/${encodeURIComponent(name)}`).then((r) => {
    if (!r.ok) throw new Error("fichier audio introuvable sur le serveur");
    return r.arrayBuffer();
  });
  loadAudio(name, req, false);
}

async function loadAudio(name, bufPromise, fitLength) {
  pausePlay();
  Object.assign(audio, { name, data: null, buffer: null, error: null, onsets: [], onsetsKey: "" });
  try {
    const buf = await bufPromise;
    const decoded = await new OfflineAudioContext(1, 1, 44100).decodeAudioData(buf);
    const samples = new Float32Array(decoded.length);
    for (let c = 0; c < decoded.numberOfChannels; c++) {
      const ch = decoded.getChannelData(c);
      for (let i = 0; i < ch.length; i++) samples[i] += ch[i];
    }
    if (decoded.numberOfChannels > 1) for (let i = 0; i < samples.length; i++) samples[i] /= decoded.numberOfChannels;
    const data = await analyze(samples, decoded.sampleRate);
    if (audio.name !== name) return;            // another file was chosen meanwhile
    audio.data = data;
    audio.buffer = decoded;                     // kept for playback
    if (fitLength && doc.audio && doc.audio.name === name) {
      const end = Math.ceil(doc.audio.offset + data.duration);
      if (end > doc.length) { doc.length = end; pushDoc(0); }
    }
    render();
  } catch (e) {
    if (audio.name !== name) return;
    audio.error = e.message || String(e);
    toast(`Audio : ${audio.error}`);
    drawAudio();
  }
}

function analyze(samples, sr) {
  return new Promise((resolve, reject) => {
    const w = new Worker("/static/audio-worker.js");
    w.onmessage = (e) => { w.terminate(); resolve(e.data); };
    w.onerror = (e) => { w.terminate(); reject(new Error(e.message || "analyse audio impossible")); };
    w.postMessage({ samples, sr }, [samples.buffer]);
  });
}

// Peak-pick the onset-strength curve. `sens` 0..1: higher = more suggestions.
function pickOnsets(d, sens) {
  const f = d.flux;
  const n = f.length;
  if (!n) return [];
  if (!d.prefix) {
    const p = new Float64Array(n + 1);
    let sq = 0;
    for (let i = 0; i < n; i++) { p[i + 1] = p[i] + f[i]; sq += f[i] * f[i]; }
    const mean = p[n] / n;
    d.prefix = p;
    d.std = Math.sqrt(Math.max(0, sq / n - mean * mean));
  }
  const k = 3.0 - 2.8 * sens;
  const W = Math.max(1, Math.round((0.03 * d.sr) / d.hop));    // local max over +-30 ms
  const M = Math.max(2, Math.round((0.1 * d.sr) / d.hop));     // local mean over +-100 ms
  const minGap = 0.06;
  const times = [];
  let lastV = 0;
  for (let i = 1; i < n - 1; i++) {
    const v = f[i];
    if (v <= 0) continue;
    let isMax = true;
    for (let j = Math.max(0, i - W), e = Math.min(n - 1, i + W); j <= e; j++) {
      if (f[j] > v || (f[j] === v && j < i)) { isMax = false; break; }
    }
    if (!isMax) continue;
    const a = Math.max(0, i - M);
    const b = Math.min(n, i + M + 1);
    if (v <= (d.prefix[b] - d.prefix[a]) / (b - a) + k * d.std) continue;
    const t = Math.max(0, (i * d.hop + FLUX_LAG) / d.sr);
    if (times.length && t - times[times.length - 1] < minGap) {
      if (v > lastV) { times[times.length - 1] = t; lastV = v; }
    } else { times.push(t); lastV = v; }
  }
  return times;
}

function currentOnsets() {
  if (!audio.data || !doc.audio) return [];
  const key = `${audio.name}|${doc.audio.sensitivity}`;
  if (audio.onsetsKey !== key) {
    audio.onsets = pickOnsets(audio.data, doc.audio.sensitivity);
    audio.onsetsKey = key;
  }
  return audio.onsets;
}

// ---------------------------------------------------------------- rendering
function renderAudio(width) {
  audioCanvas = null;
  $("tcPlay").disabled = !(doc.audio && audio.buffer);
  if (!doc.audio) { pausePlay(); $("ruler").style.cursor = ""; return; }
  $("ruler").style.cursor = "pointer";
  for (const host of [$("ruler"), $("lanes")]) {
    const ph = document.createElement("div");
    ph.className = "playhead";
    host.appendChild(ph);
  }
  updatePlayhead();
  ensureAudio();
  audioGrid = gridTimes(width);
  const a = doc.audio;

  const h = document.createElement("div");
  h.className = "thead audio";
  h.innerHTML = `<div class="arow"><div class="tname" title="${esc(a.name)}">♪ ${esc(a.name)}</div>
      <button class="btn small del" title="Retirer la piste audio">✕</button></div>
    <div class="arow"><label title="Position du début du fichier sur le timecode (s)">Début
      <input class="num small aoff" type="number" step="0.01"></label>
      <input class="asens" type="range" min="0" max="1" step="0.01" title="Sensibilité des suggestions"></div>`;
  const off = h.querySelector(".aoff");
  off.value = a.offset;
  off.onchange = () => { a.offset = Number(off.value) || 0; render(); pushDoc(0); };
  const sens = h.querySelector(".asens");
  sens.value = a.sensitivity;
  sens.oninput = () => { a.sensitivity = Number(sens.value); drawAudio(); };
  sens.onchange = () => pushDoc(0);
  h.querySelector(".del").onclick = () => {
    if (a.markers.length && !confirm(`Retirer la piste audio et ses ${a.markers.length} marqueurs ?`)) return;
    doc.audio = null;
    render();
    pushDoc(0);
  };
  $("heads").appendChild(h);

  const lane = document.createElement("div");
  lane.className = "lane audio";
  const cv = document.createElement("canvas");
  cv.className = "wave";
  lane.appendChild(cv);
  $("lanes").appendChild(lane);
  audioCanvas = cv;
  cv.addEventListener("pointerdown", onAudioClick);
  cv.addEventListener("dblclick", onAudioDblClick);
  cv.addEventListener("pointermove", (e) => { cv.style.cursor = hitAudio(e).kind ? "pointer" : "default"; });

  // guides of the kept markers across every lane
  for (const m of a.markers) {
    const g = document.createElement("div");
    g.className = "guide";
    g.style.left = (a.offset + m) * pxPerSec + "px";
    $("lanes").appendChild(g);
  }
  drawAudio();
}

function drawAudio() {
  const cv = audioCanvas;
  if (!cv || !cv.isConnected || !doc || !doc.audio) return;
  const sc = $("scroller");
  const w = sc.clientWidth;
  const hgt = AUDIO_H;
  const dpr = window.devicePixelRatio || 1;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(hgt * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(hgt * dpr);
    cv.style.width = w + "px";
    cv.style.height = hgt + "px";
  }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, hgt);
  const x0 = sc.scrollLeft;
  const off = doc.audio.offset;
  const tX = (t) => (t + off) * pxPerSec - x0;       // audio time -> canvas x

  // beat grid, to judge the BPM / bar-1 settings against the audio
  for (const gl of audioGrid) {
    const x = gl.t * pxPerSec - x0;
    if (x < 0 || x > w) continue;
    g.fillStyle = gl.kind === "bar" ? "#424855" : gl.kind === "beat" ? "#2a2f38" : "#1f232a";
    g.fillRect(Math.round(x), 0, 1, hgt);
  }

  const d = audio.data;
  if (!d) {
    g.fillStyle = audio.error ? "#e5484d" : "#8a909c";
    g.font = "13px system-ui, sans-serif";
    g.fillText(audio.error ? `Audio : ${audio.error}` : "Analyse de l'audio…", 12, hgt / 2 + 4);
    return;
  }

  // waveform
  const mid = AUDIO_TOP + (hgt - AUDIO_TOP) / 2;
  const amp = (hgt - AUDIO_TOP) / 2 - 2;
  const perBlock = d.block / d.sr;
  const nb = d.mins.length;
  g.fillStyle = "#7f8a9c";
  for (let x = 0; x < w; x++) {
    const tA = (x0 + x) / pxPerSec - off;
    let b0 = Math.floor(tA / perBlock);
    let b1 = Math.ceil((tA + 1 / pxPerSec) / perBlock);
    if (b1 <= 0 || b0 >= nb) continue;
    b0 = Math.max(0, b0);
    b1 = Math.min(nb, Math.max(b0 + 1, b1));
    let lo = 1, hi = -1;
    for (let b = b0; b < b1; b++) {
      if (d.mins[b] < lo) lo = d.mins[b];
      if (d.maxs[b] > hi) hi = d.maxs[b];
    }
    const y1 = mid - hi * amp;
    const y2 = mid - lo * amp;
    g.fillRect(x, y1, 1, Math.max(1, y2 - y1));
  }

  // suggested (grey) then kept (yellow) markers
  const kept = doc.audio.markers;
  const drawMark = (t, color, lineAlpha) => {
    const x = Math.round(tX(t));
    if (x < -6 || x > w + 6) return;
    g.globalAlpha = lineAlpha;
    g.fillStyle = color;
    g.fillRect(x, 0, 1, hgt);
    g.globalAlpha = 1;
    g.beginPath();
    g.moveTo(x - 5, 0); g.lineTo(x + 5, 0); g.lineTo(x, 9);
    g.closePath();
    g.fill();
  };
  for (const t of currentOnsets()) if (!isKept(t)) drawMark(t, "#8a909c", 0.35);
  for (const t of kept) drawMark(t, "#f5c518", 0.9);
}

const isKept = (t) => doc.audio.markers.some((m) => Math.abs(m - t) < 0.002);

// ---------------------------------------------------------------- interaction
function nearest(list, t) {
  let best = null;
  let bd = Infinity;
  for (const v of list) {
    const dd = Math.abs(v - t);
    if (dd < bd) { bd = dd; best = v; }
  }
  return [best, bd];
}

function hitAudio(e) {
  const r = audioCanvas.getBoundingClientRect();
  const t = ($("scroller").scrollLeft + e.clientX - r.left) / pxPerSec - doc.audio.offset;
  const tol = HIT_PX / pxPerSec;
  const [m, dm] = nearest(doc.audio.markers, t);
  if (m != null && dm <= tol) return { kind: "kept", t: m, at: t };
  const [o, dOn] = nearest(currentOnsets(), t);
  if (o != null && dOn <= tol) return { kind: "suggested", t: o, at: t };
  return { kind: null, at: t };
}

function setMarkers(list) {
  doc.audio.markers = [...list].sort((a, b) => a - b);
  render();
  pushDoc(0);
}

function onAudioClick(e) {
  const hit = hitAudio(e);
  if (hit.kind === "kept") setMarkers(doc.audio.markers.filter((m) => m !== hit.t));
  else if (hit.kind === "suggested") setMarkers([...doc.audio.markers, Math.round(hit.t * 1e4) / 1e4]);
}

function onAudioDblClick(e) {
  const hit = hitAudio(e);
  if (hit.kind || hit.at < 0 || !audio.data || hit.at > audio.data.duration) return;
  setMarkers([...doc.audio.markers, Math.round(hit.at * 1e4) / 1e4]);   // manual marker
}

// Called by snap(): pull a time onto a kept marker when it is close enough on screen.
function markerSnap(t) {
  if (!doc.audio || !doc.audio.markers.length) return null;
  const [m, dm] = nearest(doc.audio.markers, t - doc.audio.offset);
  return m != null && dm <= MAGNET_PX / pxPerSec ? frameSnap(m + doc.audio.offset) : null;
}

// ---------------------------------------------------------------- playback
// The browser plays the decoded file; the playhead follows the audio clock. Nothing is
// sent to the console: this is only for listening while placing points.
const player = { ctx: null, src: null, playing: false, pos: 0, t0: 0, c0: 0 };

function playheadTime() {
  if (!player.playing) return player.pos;
  const heard = player.ctx.currentTime - player.c0 - (player.ctx.outputLatency || 0);
  return player.t0 + Math.max(0, heard);
}

function startPlay() {
  if (!doc.audio || !audio.buffer || player.playing) return;
  const ctx = player.ctx || (player.ctx = new AudioContext());
  ctx.resume();
  const off = doc.audio.offset;
  if (player.pos - off >= audio.buffer.duration - 0.01) player.pos = Math.max(0, off);   // at the end: restart
  const at = player.pos - off;                  // position inside the file (may be negative)
  const src = ctx.createBufferSource();
  src.buffer = audio.buffer;
  src.connect(ctx.destination);
  const when = ctx.currentTime + 0.05;
  if (at >= 0) src.start(when, at); else src.start(when - at, 0);
  src.onended = () => { if (player.src === src) pausePlay(off + audio.buffer.duration); };
  Object.assign(player, { src, playing: true, t0: player.pos, c0: when });
  $("tcPlay").textContent = "❚❚";
  requestAnimationFrame(playTick);
}

function pausePlay(at) {
  if (!player.playing) return;
  player.pos = at != null ? at : playheadTime();
  const src = player.src;
  player.src = null;
  player.playing = false;
  src.onended = null;
  try { src.stop(); } catch (_) { /* already stopped */ }
  $("tcPlay").textContent = "▶";
  updatePlayhead();
}

function seekPlay(t) {
  const was = player.playing;
  pausePlay();
  player.pos = Math.max(0, t);
  updatePlayhead();
  if (was) startPlay();
}

function playTick() {
  if (!player.playing) return;
  updatePlayhead(true);
  requestAnimationFrame(playTick);
}

function updatePlayhead(follow) {
  const t = playheadTime();
  const x = t * pxPerSec;
  document.querySelectorAll(".playhead").forEach((el) => { el.style.left = x + "px"; });
  $("tcPos").textContent = `${fmtSec(t)} · ${musical(t)}`;
  if (follow) {
    const sc = $("scroller");
    if (x > sc.scrollLeft + sc.clientWidth - 40 || x < sc.scrollLeft) sc.scrollLeft = Math.max(0, x - 60);
  }
}

$("tcPlay").onclick = () => (player.playing ? pausePlay() : startPlay());
$("ruler").addEventListener("pointerdown", (e) => {
  if (!doc || !doc.audio) return;
  seekPlay((e.clientX - $("ruler").getBoundingClientRect().left) / pxPerSec);
});
document.addEventListener("keydown", (e) => {
  if (e.code !== "Space" || e.target.matches("input, select, textarea") || !doc || !doc.audio) return;
  e.preventDefault();
  if (document.activeElement instanceof HTMLButtonElement) document.activeElement.blur();   // no second toggle on keyup
  $("tcPlay").click();
});

// ---------------------------------------------------------------- import
$("addAudio").onclick = () => $("audioFile").click();
$("audioFile").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  if (doc.audio && doc.audio.markers.length &&
      !confirm(`Remplacer la piste audio ? Ses ${doc.audio.markers.length} marqueurs seront perdus.`)) return;
  toast("Envoi de l'audio au serveur…", true);
  try {
    const r = await fetch(`/tc/audio?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
    if (!r.ok) throw new Error((await r.text()) || `erreur ${r.status}`);
    const { name } = await r.json();
    const keep = doc.audio || {};
    doc.audio = { name, offset: keep.offset || 0, sensitivity: keep.sensitivity ?? 0.5, markers: [] };
    loadAudio(name, file.arrayBuffer(), true);
    render();
    pushDoc(0);
  } catch (err) {
    toast(`Audio : ${err.message}`);
  }
};

$("scroller").addEventListener("scroll", drawAudio);
window.addEventListener("resize", drawAudio);
