"""Blocking grandMA2 Telnet sessions, each with its own reader thread.

Every MA2 Telnet session receives the echo of *all* commands executed on the console,
so each session drains its socket continuously and dispatches cleaned lines.
"""

from __future__ import annotations

import logging
import re
import socket
import threading
import time
from collections import deque
from typing import Callable

log = logging.getLogger(__name__)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PROMPT_RE = re.compile(r"\[[^\]\n]*\]>\s*$")
PROMPT = "\x00PROMPT"  # sentinel line emitted when a command prompt is seen


def strip_iac(data: bytes) -> bytes:
    """Remove Telnet IAC negotiation sequences."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b == 0xFF and i + 1 < n:
            i += 3 if data[i + 1] in (0xFB, 0xFC, 0xFD, 0xFE) else 2
            continue
        out.append(b)
        i += 1
    return bytes(out)


class LineSplitter:
    """Turns raw Telnet bytes into clean text lines; emits PROMPT when a prompt is seen."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, data: bytes) -> list[str]:
        return [clean for clean, _raw in self.feed_pairs(data)]

    def feed_pairs(self, data: bytes) -> list[tuple[str, str]]:
        """Like feed, but each clean line comes with its raw text (ANSI colour codes and
        leading spaces kept), which table parsers need: the console counts the colour
        codes of a highlighted cell in its column width."""
        text = strip_iac(data).decode("utf-8", errors="replace").replace("\r", "")
        self._buf += text
        *lines, self._buf = self._buf.split("\n")
        out: list[tuple[str, str]] = []
        for raw in lines:
            line = ANSI_RE.sub("", raw).strip()
            if not line:
                continue
            # a prompt can be glued in front of the next echo: "[Fixture]>Executing : ..."
            m = re.match(r"^\[[^\]]*\]>(.*)$", line)
            if m:
                out.append((PROMPT, PROMPT))
                line = m.group(1).strip()
                raw = raw[raw.find("]>") + 2:]
                if not line:
                    continue
            out.append((line, raw))
        if PROMPT_RE.search(ANSI_RE.sub("", self._buf)):
            out.append((PROMPT, PROMPT))
            self._buf = ""
        return out


def sent_by(conns, cmd: str, window: float = 15.0) -> bool:
    """True if `cmd` (an echoed command) was sent by one of `conns` in the last `window` s;
    the match is consumed so a later identical command from elsewhere still counts."""
    key, now = _norm(cmd), time.monotonic()
    for c in conns:
        for item in list(c.sent):
            if item[1] == key and now - item[0] < window:
                try:
                    c.sent.remove(item)
                except ValueError:
                    pass
                return True
    return False


def _norm(cmd: str) -> str:
    return " ".join(cmd.split()).casefold()


class MA2Connection:
    """One Telnet session with auto-reconnect. Thread-safe `send`."""

    def __init__(self, host: str, port: int, user: str, password: str, name: str) -> None:
        self.host, self.port, self.user, self.password, self.name = host, port, user, password, name
        self._sock: socket.socket | None = None
        self._wlock = threading.Lock()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._listeners: list[Callable[[str], None]] = []
        self._raw = ""  # raw text of the line being dispatched (reader thread only)
        # normalised commands sent recently, so their echo can be told from other sources
        self.sent: deque[tuple[float, str]] = deque(maxlen=256)
        self._on_state: list[Callable[[bool], None]] = []

    # -- public -------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def add_listener(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def on_state(self, fn: Callable[[bool], None]) -> None:
        self._on_state.append(fn)

    def start(self) -> None:
        threading.Thread(target=self._supervise, name=f"ma2-{self.name}", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._close()

    def wait_connected(self, timeout: float) -> bool:
        return self._connected.wait(timeout)

    def send(self, *cmds: str) -> bool:
        """Send one or more commands in a single write. Returns False if not connected."""
        sock = self._sock
        if sock is None or not self.connected:
            return False
        payload = "".join(c + "\r\n" for c in cmds).encode()
        now = time.monotonic()
        self.sent.extend((now, _norm(c)) for c in cmds)
        try:
            with self._wlock:
                sock.sendall(payload)
            return True
        except OSError as e:
            log.warning("%s: send failed: %s", self.name, e)
            self._close()
            return False

    # -- internals ----------------------------------------------------------
    def _set_connected(self, value: bool) -> None:
        was = self.connected
        if value:
            self._connected.set()
        else:
            self._connected.clear()
        if was != value:
            for fn in self._on_state:
                try:
                    fn(value)
                except Exception:  # noqa: BLE001
                    log.exception("state listener failed")

    def _close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        self._set_connected(False)

    def _supervise(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self._run_once()
                backoff = 1.0
            except OSError as e:
                log.info("%s: connection error: %s", self.name, e)
            self._close()
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 10.0)

    def _run_once(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=3)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.2)
        self._sock = sock
        splitter = LineSplitter()
        logged_in = False
        sock.sendall(f'login "{self.user}" "{self.password}"\r\n'.encode())
        deadline = time.monotonic() + 5
        while not self._stop.is_set():
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                if not logged_in and time.monotonic() > deadline:
                    raise OSError("login timeout")
                continue
            if not chunk:
                raise OSError("connection closed by console")
            for line, raw in splitter.feed_pairs(chunk):
                self._raw = raw
                if not logged_in:
                    if line.startswith("Logged in as User") and self.user in line:
                        logged_in = True
                        log.info("%s: logged in as %s", self.name, self.user)
                        self._set_connected(True)
                    continue
                self._dispatch(line)

    def _dispatch(self, line: str) -> None:
        for fn in self._listeners:
            try:
                fn(line)
            except Exception:  # noqa: BLE001
                log.exception("line listener failed")


class ControlSession(MA2Connection):
    """Request/response session: send a command, collect lines until its prompt."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._req_lock = threading.Lock()
        self._collect: list[str] | None = None
        self._collect_raw: list[str] = []
        self._expect = ""
        self._started = False
        self._until: Callable[[str], bool] = lambda line: line == PROMPT
        self._done = threading.Event()
        self.add_listener(self._on_line)

    def request(self, cmd: str, timeout: float = 4.0) -> list[str]:
        """Send `cmd`, collect the lines between its echo and the next prompt."""
        with self._req_lock:
            return self._exchange(cmd, timeout, expect_echo=True, until=None)

    def request_raw(self, cmd: str, timeout: float = 4.0) -> list[str]:
        """Like request, but the lines keep their colour codes and leading spaces."""
        with self._req_lock:
            self._exchange(cmd, timeout, expect_echo=True, until=None)
            return list(self._collect_raw)

    @property
    def lock(self) -> threading.Lock:
        """Hold this around several `exchange` calls that must not interleave
        (e.g. a command and the answer to its confirmation pop-up)."""
        return self._req_lock

    def exchange(self, cmd: str, timeout: float = 6.0, expect_echo: bool = True,
                 until: Callable[[str], bool] | None = None) -> list[str]:
        """One exchange; caller must hold `lock`. `until(line)` ends it (the matching
        line is included); None means "until the prompt". Answers typed into a console
        pop-up (like "1") are not echoed: pass expect_echo=False for them."""
        return self._exchange(cmd, timeout, expect_echo, until)

    def _exchange(self, cmd: str, timeout: float, expect_echo: bool,
                  until: Callable[[str], bool] | None) -> list[str]:
        self._until = until or (lambda line: line == PROMPT)
        self._collect, self._expect, self._started = [], _norm(cmd), not expect_echo
        self._collect_raw = []
        self._done.clear()
        if not self.send(cmd):
            self._collect = None
            raise ConnectionError(f"{self.name}: not connected")
        ok = self._done.wait(timeout)
        lines, self._collect = self._collect or [], None
        if not ok:
            raise TimeoutError(f"{self.name}: no answer after {cmd!r}")
        return lines

    def _on_line(self, line: str) -> None:
        if self._collect is None:
            return
        if not self._started:
            if line.startswith("Executing :") and _norm(line[len("Executing :"):]) == self._expect:
                self._started = True
            elif line.startswith("Error #"):
                # a rejected command (e.g. Assign on a missing cue: "Error #72") is not echoed
                self._collect.append(line)
                self._collect_raw.append(self._raw)
                self._done.set()
            return
        if self._until(line):
            if line != PROMPT:
                self._collect.append(line)
                self._collect_raw.append(self._raw)
            self._done.set()
        elif line != PROMPT:
            self._collect.append(line)
            self._collect_raw.append(self._raw)


class PlaySession(MA2Connection):
    """Fire-and-forget session for step commands; measures echo latency."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._pending: dict[str, deque[float]] = {}
        self._plock = threading.Lock()
        self.latencies: deque[float] = deque(maxlen=1000)
        self.add_listener(self._on_line)

    def send_step(self, cmds: list[str]) -> bool:
        # One line per command, on purpose. Joining them ("Go Executor 1.1 ; Go Executor 1.2")
        # does NOT reduce the console feedback: grandMA2 still echoes one "Executing : ..."
        # line per command (checked on onPC 3.9.60, 2026-12-13). Separate lines also let
        # latency be matched per command, against its own echo.
        if not cmds:
            return True
        now = time.perf_counter()
        with self._plock:
            for c in cmds:
                q = self._pending.setdefault(_norm(c), deque(maxlen=64))
                q.append(now)
        return self.send(*cmds)

    def latency_p99_ms(self) -> float:
        lat = sorted(self.latencies)
        if not lat:
            return 0.0
        return lat[min(len(lat) - 1, int(0.99 * len(lat)))] * 1000

    def _on_line(self, line: str) -> None:
        if not line.startswith("Executing :"):
            return
        key = _norm(line[len("Executing :"):])
        now = time.perf_counter()
        with self._plock:
            q = self._pending.get(key)
            if q:
                self.latencies.append(now - q.popleft())
