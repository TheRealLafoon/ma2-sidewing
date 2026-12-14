"""App-clocked playback test: the script is the clock and sends one Telnet command per step.

Plays a fixed 16-step pattern at a given BPM/swing for N seconds and measures, for every
command sent, the delay until the console echoes `Executing : <cmd>` on this session.

Usage:
    python play_test.py --bpm 122 --swing 0.5 --seconds 60
"""

import argparse
import re
import socket
import statistics
import threading
import time

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
EXEC_RE = re.compile(r"Executing : (.+?)\s*$")

# step (1..16) -> list of executors to Go
PATTERN = {s: [] for s in range(1, 17)}
for s in (1, 5, 9, 13):
    PATTERN[s].append("1.1")          # kick, red row
for s in (5, 13):
    PATTERN[s].append("1.2")          # snare, green row
for s in (3, 7, 11, 15):
    PATTERN[s].append("1.3")          # hat, blue row
for s in range(1, 17):
    PATTERN[s].append(f"1.{5 + (s - 1) % 4}")  # sweep LED 13..16


def strip_telnet(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        b = data[i]
        if b == 0xFF and i + 1 < len(data):
            i += 3 if data[i + 1] in (0xFB, 0xFC, 0xFD, 0xFE) else 2
            continue
        out.append(b)
        i += 1
    return bytes(out)


def step_durations(bpm: float, swing: float) -> list[float]:
    """Seconds per 16th step; odd steps (on-beat/8th) are long, even ones short."""
    pair = 2 * 60.0 / bpm / 4
    return [pair * swing if s % 2 == 1 else pair * (1 - swing) for s in range(1, 17)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30000)
    ap.add_argument("--user", default="administrator")
    ap.add_argument("--password", default="admin")
    ap.add_argument("--bpm", type=float, default=122)
    ap.add_argument("--swing", type=float, default=0.5)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--one-line", action="store_true", help="send a step's Go commands as one ';' line")
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=5)
    s.sendall(f'login "{args.user}" "{args.password}"\r\n'.encode())
    time.sleep(0.8)

    sent: dict[str, list[float]] = {}     # command text -> queue of send times
    latencies: list[float] = []
    lock = threading.Lock()
    stop = threading.Event()

    def reader() -> None:
        s.settimeout(0.2)
        buf = b""
        while not stop.is_set():
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            now = time.perf_counter()
            if not chunk:
                break
            buf += strip_telnet(chunk)
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                line = ANSI_RE.sub("", raw.decode(errors="replace"))
                m = EXEC_RE.search(line)
                if not m:
                    continue
                cmd = m.group(1).strip()
                with lock:
                    q = sent.get(cmd)
                    if q:
                        latencies.append(now - q.pop(0))

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(0.5)

    durs = step_durations(args.bpm, args.swing)
    send_err: list[float] = []
    t_next = time.perf_counter() + 0.2
    t_end = t_next + args.seconds
    step = 1
    while t_next < t_end:
        # sleep coarse, then spin for the last ms for accurate timing
        while True:
            d = t_next - time.perf_counter()
            if d <= 0:
                break
            time.sleep(d - 0.002 if d > 0.003 else 0)
        cmds = [f"Go Executor {e}" for e in PATTERN[step]]
        lines = ["; ".join(cmds)] if args.one_line else cmds
        t_send = time.perf_counter()
        send_err.append(t_send - t_next)
        payload = b""
        with lock:
            for c in cmds:
                sent.setdefault(c, []).append(t_send)
        for ln in lines:
            payload += (ln + "\r\n").encode()
        s.sendall(payload)
        t_next += durs[step - 1]
        step = step % 16 + 1

    time.sleep(1.0)
    stop.set()
    th.join(timeout=1)
    s.close()

    print(f"bpm={args.bpm} swing={args.swing:.2f} one_line={args.one_line}")
    print(f"scheduler error   : mean {statistics.mean(send_err)*1000:.2f} ms, max {max(send_err)*1000:.2f} ms")
    if latencies:
        lat_ms = sorted(x * 1000 for x in latencies)
        p = lambda q: lat_ms[min(len(lat_ms) - 1, int(q * len(lat_ms)))]
        print(f"echoes matched    : {len(lat_ms)}")
        print(f"echo latency      : mean {statistics.mean(lat_ms):.1f} ms, stdev {statistics.pstdev(lat_ms):.1f} ms")
        print(f"                    p50 {p(0.5):.1f}  p95 {p(0.95):.1f}  p99 {p(0.99):.1f}  max {lat_ms[-1]:.1f} ms")
    else:
        print("no echoes matched")
    unmatched = sum(len(v) for v in sent.values())
    print(f"commands w/o echo : {unmatched}")


if __name__ == "__main__":
    main()
