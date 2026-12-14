"""Load ramp: how many tracks (commands per step) can the console take?

For each level N, every 16th step sends N `Go Executor x` commands (cycling over
--execs) for --seconds, then reports echo latency, lost commands and onPC CPU.

Usage:
    python stress_test.py --bpm 123 --levels 4,8,16,32,64 --seconds 20
"""

import argparse
import ctypes
import re
import socket
import subprocess
import threading
import time
from ctypes import wintypes

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
EXEC_RE = re.compile(r"Executing : (.+?)\s*$")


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


class ProcCPU:
    """CPU time of the onPC process (Windows), in seconds."""

    def __init__(self, image: str = "gma2onpc.exe") -> None:
        self.h = None
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True).stdout
        m = re.search(r'"[^"]+","(\d+)"', out)
        if m:
            self.h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(m.group(1)))

    def seconds(self) -> float:
        if not self.h:
            return float("nan")
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        ctypes.windll.kernel32.GetProcessTimes(self.h, ctypes.byref(c), ctypes.byref(e),
                                               ctypes.byref(k), ctypes.byref(u))
        ft = lambda f: (f.dwHighDateTime << 32 | f.dwLowDateTime) / 1e7  # noqa: E731
        return ft(k) + ft(u)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30000)
    ap.add_argument("--bpm", type=float, default=123)
    ap.add_argument("--levels", default="0,4,8,16,32,64")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--execs", default="1.1,1.2,1.3,1.4,1.5,1.6,1.7,1.8")
    ap.add_argument("--abort-ms", type=float, default=500, help="stop the ramp if p99 exceeds this")
    args = ap.parse_args()
    execs = args.execs.split(",")

    s = socket.create_connection((args.host, args.port), timeout=5)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.sendall(b'login "administrator" "admin"\r\n')
    time.sleep(0.8)

    lock = threading.Lock()
    sent: dict[str, list[float]] = {}
    lat: list[float] = []
    stop = threading.Event()

    def reader() -> None:
        s.settimeout(0.2)
        buf = b""
        while not stop.is_set():
            try:
                chunk = s.recv(262144)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            now = time.perf_counter()
            buf += strip_telnet(chunk)
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                m = EXEC_RE.search(ANSI_RE.sub("", raw.decode(errors="replace")))
                if m:
                    with lock:
                        q = sent.get(m.group(1).strip())
                        if q:
                            lat.append(now - q.pop(0))

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(0.3)
    cpu = ProcCPU()
    step_s = 60.0 / args.bpm / 4

    print(f"{'tracks':>6} {'cmd/s':>6} {'sent':>6} {'lost':>5} {'p50':>6} {'p99':>7} {'max':>7} "
          f"{'late':>5} {'onPC CPU':>9}")
    for n in (int(x) for x in args.levels.split(",")):
        with lock:
            sent.clear()
            lat.clear()
        cmds = [f"Go Executor {execs[i % len(execs)]}" for i in range(n)]
        payload = "".join(c + "\r\n" for c in cmds).encode()
        c0, w0 = cpu.seconds(), time.perf_counter()
        t_next = time.perf_counter() + 0.1
        t_end = t_next + args.seconds
        total = late = 0
        while t_next < t_end:
            while (d := t_next - time.perf_counter()) > 0:
                time.sleep(d - 0.002 if d > 0.003 else 0)
            t = time.perf_counter()
            if t - t_next > 0.010:
                late += 1
            with lock:
                for c in cmds:
                    sent.setdefault(c, []).append(t)
            if payload:
                s.sendall(payload)
            total += n
            t_next += step_s
        time.sleep(1.5)  # let echoes arrive
        c1, w1 = cpu.seconds(), time.perf_counter()
        with lock:
            l_ms = sorted(x * 1000 for x in lat)
            lost = sum(len(v) for v in sent.values())
        p = lambda q: l_ms[min(len(l_ms) - 1, int(q * len(l_ms)))] if l_ms else float("nan")  # noqa: E731
        print(f"{n:6d} {n / step_s:6.0f} {total:6d} {lost:5d} {p(0.5):6.1f} {p(0.99):7.1f} "
              f"{(l_ms[-1] if l_ms else float('nan')):7.1f} {late:5d} "
              f"{(c1 - c0) / (w1 - w0) * 100:8.0f}%", flush=True)
        if l_ms and p(0.99) > args.abort_ms:
            print("p99 over limit, stopping ramp")
            break
        time.sleep(2)

    stop.set()
    s.close()
    print("(onPC CPU = % of one core; level 0 = idle baseline)")


if __name__ == "__main__":
    main()
