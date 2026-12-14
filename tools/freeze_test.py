"""Freeze reproduction: does an unread Telnet session block the console?

Phases:
  1. baseline  : this script plays a pattern (app-clocked) and reads its own echoes.
  2. unread    : a second session logs in with a tiny receive buffer and never reads.
                 Runs until echoes stall (> --stall s without any) or --max-unread s.
  3. recovery  : the unread socket is closed; does the echo stream resume?

Prints one line per second: commands sent, echoes received, worst latency, pending.

Usage:
    python freeze_test.py --bpm 123 --baseline 15 --max-unread 180 --recovery 20
"""

import argparse
import re
import socket
import threading
import time

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
EXEC_RE = re.compile(r"Executing : (.+?)\s*$")

PATTERN = {s: [] for s in range(1, 17)}
for s in (1, 5, 9, 13):
    PATTERN[s].append("1.1")
for s in (5, 13):
    PATTERN[s].append("1.2")
for s in (3, 7, 11, 15):
    PATTERN[s].append("1.3")
for s in range(1, 17):
    PATTERN[s].append(f"1.{5 + (s - 1) % 4}")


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30000)
    ap.add_argument("--user", default="administrator")
    ap.add_argument("--password", default="admin")
    ap.add_argument("--bpm", type=float, default=123)
    ap.add_argument("--baseline", type=float, default=15)
    ap.add_argument("--max-unread", type=float, default=180)
    ap.add_argument("--recovery", type=float, default=20)
    ap.add_argument("--stall", type=float, default=2.0)
    ap.add_argument("--rcvbuf", type=int, default=4096)
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=5)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.sendall(f'login "{args.user}" "{args.password}"\r\n'.encode())
    time.sleep(0.8)

    lock = threading.Lock()
    sent: dict[str, list[float]] = {}
    stats = {"sent": 0, "echo": 0, "maxlat": 0.0, "last_echo": time.perf_counter()}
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
            if not chunk:
                break
            now = time.perf_counter()
            buf += strip_telnet(chunk)
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                m = EXEC_RE.search(ANSI_RE.sub("", raw.decode(errors="replace")))
                if not m:
                    continue
                with lock:
                    q = sent.get(m.group(1).strip())
                    if q:
                        lat = now - q.pop(0)
                        stats["echo"] += 1
                        stats["maxlat"] = max(stats["maxlat"], lat)
                        stats["last_echo"] = now

    threading.Thread(target=reader, daemon=True).start()

    step_s = 60.0 / args.bpm / 4
    t0 = time.perf_counter()
    t_next = t0 + 0.2
    step = 1
    phase = "baseline"
    phase_start = t0
    unread: socket.socket | None = None
    next_report = t0 + 1
    stalled_at = None
    resumed_at = None

    def report(now: float) -> None:
        with lock:
            pend = sum(len(v) for v in sent.values())
            line = (f"{now - t0:6.1f}s {phase:9s} sent={stats['sent']:3d} echo={stats['echo']:3d} "
                    f"maxlat={stats['maxlat'] * 1000:7.1f}ms pending={pend:4d} "
                    f"silence={now - stats['last_echo']:5.1f}s")
            stats["sent"] = stats["echo"] = 0
            stats["maxlat"] = 0.0
        print(line, flush=True)

    while True:
        now = time.perf_counter()
        # phase transitions
        if phase == "baseline" and now - phase_start >= args.baseline:
            unread = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            unread.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, args.rcvbuf)
            unread.connect((args.host, args.port))
            unread.sendall(f'login "{args.user}" "{args.password}"\r\n'.encode())
            phase, phase_start = "unread", now
            print(f"--- unread session opened (SO_RCVBUF={args.rcvbuf}), never read from now on", flush=True)
        elif phase == "unread":
            silence = now - stats["last_echo"]
            if stalled_at is None and silence > args.stall:
                stalled_at = now
                print(f"--- STALL: no echo for {silence:.1f}s after {now - phase_start:.1f}s unread", flush=True)
            if (stalled_at and now - stalled_at > 5) or now - phase_start >= args.max_unread:
                unread.close()
                unread = None
                phase, phase_start = "recovery", now
                print("--- unread session closed", flush=True)
        elif phase == "recovery":
            if stalled_at and resumed_at is None and stats["last_echo"] > phase_start:
                resumed_at = stats["last_echo"]
                print(f"--- RESUMED {resumed_at - phase_start:.2f}s after closing", flush=True)
            if now - phase_start >= args.recovery:
                break

        if now >= next_report:
            report(now)
            next_report += 1

        d = t_next - time.perf_counter()
        if d > 0:
            time.sleep(min(d, 0.05) - 0.002 if d > 0.003 else 0)
            continue
        cmds = [f"Go Executor {e}" for e in PATTERN[step]]
        t_send = time.perf_counter()
        with lock:
            for c in cmds:
                sent.setdefault(c, []).append(t_send)
            stats["sent"] += len(cmds)
        try:
            s.sendall("".join(c + "\r\n" for c in cmds).encode())
        except OSError as e:
            print(f"--- send failed: {e}", flush=True)
            break
        t_next += step_s
        step = step % 16 + 1

    stop.set()
    s.close()
    if unread:
        unread.close()
    print("=== RESULT:", "stall reproduced" if stalled_at else "no stall", "/",
          "recovered" if resumed_at else ("no recovery" if stalled_at else "-"), flush=True)


if __name__ == "__main__":
    main()
