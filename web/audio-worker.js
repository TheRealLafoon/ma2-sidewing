"use strict";
// Audio analysis for the timecode editor's reference track (runs off the UI thread).
// In : {samples: Float32Array (mono), sr}
// Out: {sr, block, mins, maxs, hop, flux, duration}
//   mins/maxs : waveform min/max per `block` samples (for drawing at any zoom)
//   flux      : onset strength per `hop` samples (log-magnitude spectral flux);
//               flux[n] belongs to time (n * hop + FLUX_LAG) / sr
const N = 1024;          // FFT size
const BLOCK = 32;        // samples per waveform block

function makeFFT(n) {
  const rev = new Uint32Array(n);
  const bits = Math.log2(n);
  for (let i = 0; i < n; i++) {
    let r = 0;
    for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b);
    rev[i] = r;
  }
  const cos = new Float32Array(n / 2);
  const sin = new Float32Array(n / 2);
  for (let i = 0; i < n / 2; i++) {
    cos[i] = Math.cos((2 * Math.PI * i) / n);
    sin[i] = Math.sin((2 * Math.PI * i) / n);
  }
  return (re, im) => {
    for (let i = 0; i < n; i++) {
      const j = rev[i];
      if (j > i) { const t = re[i]; re[i] = re[j]; re[j] = t; }
    }
    im.fill(0);
    for (let size = 2; size <= n; size <<= 1) {
      const half = size >> 1;
      const step = n / size;
      for (let s = 0; s < n; s += size) {
        for (let k = 0, t = 0; k < half; k++, t += step) {
          const a = s + k;
          const b = a + half;
          const xr = re[b] * cos[t] + im[b] * sin[t];
          const xi = im[b] * cos[t] - re[b] * sin[t];
          re[b] = re[a] - xr; im[b] = im[a] - xi;
          re[a] += xr; im[a] += xi;
        }
      }
    }
  };
}

onmessage = (e) => {
  const { samples, sr } = e.data;
  const len = samples.length;

  // waveform blocks
  const nb = Math.ceil(len / BLOCK);
  const mins = new Float32Array(nb);
  const maxs = new Float32Array(nb);
  for (let b = 0, i = 0; b < nb; b++) {
    let lo = 1, hi = -1;
    for (const end = Math.min(len, i + BLOCK); i < end; i++) {
      const v = samples[i];
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    mins[b] = lo; maxs[b] = hi;
  }

  // spectral flux
  const hop = Math.round(sr / 200);              // 5 ms
  const frames = Math.max(0, Math.floor((len - N) / hop) + 1);
  const flux = new Float32Array(frames);
  const win = new Float32Array(N);
  for (let i = 0; i < N; i++) win[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (N - 1));
  const fft = makeFFT(N);
  const re = new Float32Array(N);
  const im = new Float32Array(N);
  let prev = new Float32Array(N / 2);
  let cur = new Float32Array(N / 2);
  // Three bands, each normalised on its own: a kick only moves a few low bins and would
  // drown under broadband hits (hats, snares) in a single full-spectrum sum.
  const edges = [1, Math.max(2, Math.round((200 * N) / sr)), Math.round((2500 * N) / sr), N / 2];
  const bands = [new Float32Array(frames), new Float32Array(frames), new Float32Array(frames)];
  for (let f = 0; f < frames; f++) {
    const o = f * hop;
    for (let i = 0; i < N; i++) re[i] = samples[o + i] * win[i];
    fft(re, im);
    for (let b = 0; b < 3; b++) {
      let sum = 0;
      for (let k = edges[b]; k < edges[b + 1]; k++) {
        const m = Math.log1p(20 * Math.hypot(re[k], im[k]));
        cur[k] = m;
        const d = m - prev[k];
        if (d > 0) sum += d;
      }
      bands[b][f] = f ? sum : 0;
    }
    const t = prev; prev = cur; cur = t;
  }
  for (const band of bands) {
    let s = 0, sq = 0;
    for (let f = 0; f < frames; f++) { s += band[f]; sq += band[f] * band[f]; }
    const mean = frames ? s / frames : 0;
    const std = Math.sqrt(Math.max(1e-12, frames ? sq / frames - mean * mean : 0));
    for (let f = 0; f < frames; f++) {
      const v = band[f] / std;
      if (v > flux[f]) flux[f] = v;
    }
  }

  postMessage({ sr, block: BLOCK, mins, maxs, hop, flux, duration: len / sr },
    [mins.buffer, maxs.buffer, flux.buffer]);
};
