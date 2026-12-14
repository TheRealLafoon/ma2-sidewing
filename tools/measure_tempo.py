"""Measure the real tempo of the MA2 step sequencer from the clock-track echoes.

Opens its own Telnet session, optionally sets the BPM and restarts the sequencer,
then timestamps every `Seq 100 Cue N Part 0 : SetVar $SEQ_BEAT=n` echo and reports
the measured beat period vs the requested BPM.

Usage:
    python measure_tempo.py --bpm 120 --seconds 60 --restart
"""

import argparse
import re
import socket
import statistics
import time

BEAT_RE = re.compile(r"Seq (\d+) Cue (\d+) Part \d+ : SetVar \$SEQ_BEAT=(\d)")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def strip_telnet(data: bytes) -> bytes:
    """Drop Telnet IAC negotiation sequences (good enough for MA2)."""
    out = bytearray()
    i = 0
    while i < len(data):
        b = data[i]
        if b == 0xFF and i + 1 < len(data):
            cmd = data[i + 1]
            i += 3 if cmd in (0xFB, 0xFC, 0xFD, 0xFE) else 2
            continue
        out.append(b)
        i += 1
    return bytes(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30000)
    ap.add_argument("--user", default="administrator")
    ap.add_argument("--password", default="admin")
    ap.add_argument("--bpm", type=float, help="set SpecialMaster 3.16 to this BPM first")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--restart", action="store_true", help="run Macro 1 before measuring")
    ap.add_argument("--clock-seq", type=int, default=100)
    ap.add_argument("--cmd", action="append", default=[], help="extra command to send first (repeatable)")
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=5)
    s.settimeout(0.2)

    def send(cmd: str) -> None:
        s.sendall((cmd + "\r\n").encode())

    send(f'login "{args.user}" "{args.password}"')
    time.sleep(0.5)
    for c in args.cmd:
        send(c)
        time.sleep(0.2)
    if args.bpm is not None:
        send(f"SpecialMaster 3.16 At {args.bpm}")
    if args.restart:
        send("Macro 1")

    beats: list[tuple[float, int]] = []
    buf = b""
    t_end = time.perf_counter() + args.seconds
    while time.perf_counter() < t_end:
        try:
            chunk = s.recv(65536)
        except socket.timeout:
            continue
        now = time.perf_counter()
        if not chunk:
            break
        buf += strip_telnet(chunk)
        *lines, buf = buf.split(b"\n")
        for raw in lines:
            line = ANSI_RE.sub("", raw.decode(errors="replace"))
            m = BEAT_RE.search(line)
            if m and int(m.group(1)) == args.clock_seq:
                beats.append((now, int(m.group(3))))
    s.close()

    # Skip the first 2 beats (start-up transient).
    beats = beats[2:]
    if len(beats) < 4:
        print(f"Not enough beats captured ({len(beats)}). Is the sequencer running?")
        return

    # Unwrap beat numbers (1..4) into a monotonic beat index, tolerating missed echoes
    # by also using elapsed time to pick the right number of bars skipped.
    t0 = beats[0][0]
    idx = [0]
    for (ta, ba), (tb, bb) in zip(beats, beats[1:]):
        step = (bb - ba) % 4 or 4
        idx.append(idx[-1] + step)
    times = [t for t, _ in beats]

    # First-pass period from consecutive (non-gap) beats, then fix gaps longer than a bar.
    deltas = [(tb - ta) / (ib - ia) for (ta, tb, ia, ib) in zip(times, times[1:], idx, idx[1:])]
    p0 = statistics.median(deltas)
    fixed = [0]
    for ta, tb, ia, ib in zip(times, times[1:], idx, idx[1:]):
        step = ib - ia
        n_bars = round(((tb - ta) / p0 - step) / 4)
        fixed.append(fixed[-1] + step + 4 * max(0, n_bars))
    idx = fixed

    # Least-squares fit time = a + period * index
    n = len(idx)
    mx, my = sum(idx) / n, sum(times) / n
    period = sum((x - mx) * (y - my) for x, y in zip(idx, times)) / sum((x - mx) ** 2 for x in idx)
    residuals = [y - (my + period * (x - mx)) for x, y in zip(idx, times)]
    measured_bpm = 60.0 / period
    jitter_ms = statistics.pstdev(residuals) * 1000
    intervals = [b - a for a, b in zip(times, times[1:])]
    expected = idx[-1] - idx[0] + 1
    gaps = [(round(ta - t0, 1), round((tb - ta) * 1000)) for ta, tb in zip(times, times[1:]) if tb - ta > 1.5 * p0]

    print(f"span               : {times[-1] - t0:.1f} s")
    print(f"beats captured     : {len(beats)} of {expected} expected ({expected - len(beats)} missed)")
    if gaps:
        print(f"gaps (t s, ms)     : {gaps[:10]}{' ...' if len(gaps) > 10 else ''}")
    print(f"mean beat period   : {period * 1000:.2f} ms")
    print(f"measured BPM       : {measured_bpm:.3f}")
    if args.bpm:
        err = (measured_bpm / args.bpm - 1) * 100
        print(f"requested BPM      : {args.bpm:.3f}")
        print(f"tempo error        : {err:+.3f} %  (correction factor x{args.bpm / measured_bpm:.5f})")
        drift_per_min = (measured_bpm - args.bpm)
        print(f"drift vs music     : {drift_per_min:+.2f} beats per minute")
    print(f"timing jitter      : {jitter_ms:.1f} ms (stdev of fit residuals)")
    print(f"min / max interval : {min(intervals) * 1000:.1f} / {max(intervals) * 1000:.1f} ms")


if __name__ == "__main__":
    main()
