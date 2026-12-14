"""aiohttp server: serves the web UI and the WebSocket API, wires model <-> scheduler <-> console."""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from .executors import ExecutorInfo, parse_list
from .model import Pattern, StepTarget, release_command
from .scheduler import Scheduler
from .sequences import (DEFAULT_TEMPLATES, MODES, TRIGS, apply_edit, classify_change, delete_cues, label_command, undo_delete,
                        list_macros, list_sequences, read_cues, run_command)
from . import macros as mc
from .tc_console import export_timecode, list_timecodes, upload_timecode
from .telnet import ControlSession, PlaySession, sent_by
from .timecode import COMMANDS, FADERS, TcStore, safe_audio_name

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_AUDIO_BYTES = 300 * 1024 * 1024
NUDGE = 0.02          # +/- 2 % while a nudge button is held
TAP_RESET_S = 2.0     # a pause longer than this starts a new tap sequence


class App:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        ma = cfg["ma2"]
        self.pattern = Pattern(cfg.get("tracks", 4))
        self.play = PlaySession(ma["host"], ma["port"], ma["user"], ma["password"], "play")
        self.control = ControlSession(ma["host"], ma["port"], ma["user"], ma["password"], "control")
        self.sched = Scheduler(fire=self._fire, on_step=self._on_step)
        self.executors: list[ExecutorInfo] = []
        self.clients: set[web.WebSocketResponse] = set()
        self.position: int | None = None
        self.taps: list[float] = []
        self.state_file = Path(cfg.get("state_file", "state.json"))
        self.loop: asyncio.AbstractEventLoop | None = None
        self._save_handle: asyncio.TimerHandle | None = None
        self.tc = TcStore()
        self.tc_file = Path(cfg.get("timecode_file", "timecode.json"))
        self.audio_dir = Path(cfg.get("audio_dir", "audio"))
        self._tc_save_handle: asyncio.TimerHandle | None = None
        self.templates_file = Path(cfg.get("templates_file", "templates.json"))
        # last cue delete made by this app, while it is still the session's last action
        # (any later Assign/Label/command would be what Oops undoes instead)
        self.last_delete: dict[str, Any] | None = None
        self.sq_execs: dict[str, int] = {}     # executor -> sequence, from the last sqInit
        self._last_activity = 0.0
        self._held: set[str] = set()             # Flash/Temp currently pressed by the pattern

    # -- lifecycle --------------------------------------------------------------
    async def startup(self, _app: web.Application) -> None:
        self.loop = asyncio.get_running_loop()
        self._load_state()
        self._load_tc()
        self.play.on_state(lambda ok: self._threadsafe(self._on_conn_change, "play", ok))
        self.control.on_state(lambda ok: self._threadsafe(self._on_conn_change, "control", ok))
        self.control.add_listener(self._on_console_line)
        self.play.start()
        self.control.start()
        self.sched.start()
        self._stats_task = asyncio.create_task(self._stats_loop())

    async def shutdown(self, _app: web.Application) -> None:
        self._save_now()
        self._save_tc_now()
        self.sched.quit()
        self._release_all()
        self.play.stop()
        self.control.stop()
        for ws in list(self.clients):
            await ws.close()

    # -- scheduler callbacks (scheduler thread) ---------------------------------
    def _fire(self, step: int) -> None:
        cmds = self.pattern.commands_for(step)
        holds = self.pattern.holds_for(step)
        # Flash/Temp stay pressed while the following steps keep them, then are released;
        # releases go first so a press on another executor is not masked.
        releases = [release_command(c) for c in sorted(self._held - holds)]
        cmds = releases + [c for c in cmds if c not in self._held]
        self._held = holds
        if cmds:
            self.play.send_step(cmds)

    def _release_all(self) -> None:
        held, self._held = self._held, set()
        if held:
            self.play.send_step([release_command(c) for c in sorted(held)])

    def _on_step(self, step: int, _t: float) -> None:
        self.position = step
        self._threadsafe(self._broadcast_nowait, {"type": "position", "step": step})

    # -- helpers ----------------------------------------------------------------
    def _threadsafe(self, fn, *args) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(fn, *args)

    def _broadcast_nowait(self, msg: dict[str, Any]) -> None:
        asyncio.ensure_future(self.broadcast(msg))

    async def broadcast(self, msg: dict[str, Any]) -> None:
        if not self.clients:
            return
        data = json.dumps(msg)
        dead = []
        for ws in self.clients:
            try:
                await ws.send_str(data)
            except (ConnectionError, RuntimeError):
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def state(self) -> dict[str, Any]:
        return {
            "type": "state",
            "bpm": self.sched.bpm,
            "swing": self.sched.swing,
            "playing": self.sched.playing,
            "position": self.position,
            "tracks": self.pattern.to_dict(),
            "executors": [asdict(e) for e in self.executors],
            "connection": {"play": self.play.connected, "control": self.control.connected},
            "stats": self._stats(),
        }

    def _stats(self) -> dict[str, Any]:
        return {"latencyP99Ms": round(self.play.latency_p99_ms(), 1), "skippedSteps": self.sched.skipped}

    async def _stats_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            await self.broadcast({"type": "stats", **self._stats()})

    def _on_conn_change(self, which: str, ok: bool) -> None:
        self._broadcast_nowait({"type": "connection", "play": self.play.connected, "control": self.control.connected})
        if which == "control" and not ok:
            self.last_delete = None        # the Oops list belonged to the lost session
        if which == "control" and ok:
            asyncio.ensure_future(self.refresh_executors())

    async def refresh_executors(self) -> None:
        scan = self.cfg.get("executor_scan", "1.1 Thru 1.100")
        try:
            lines = await asyncio.to_thread(self.control.request, f"List Executor {scan}", 6.0)
        except (ConnectionError, TimeoutError) as e:
            log.warning("executor refresh failed: %s", e)
            await self.broadcast({"type": "error", "message": f"Liste des executors impossible : {e}"})
            return
        self.executors = parse_list(lines)
        log.info("found %d executors", len(self.executors))
        await self.broadcast({"type": "executors", "executors": [asdict(e) for e in self.executors]})

    # -- persistence --------------------------------------------------------------
    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.pattern.load(d.get("tracks", []))
            self.sched.set_bpm(d.get("bpm", 120))
            self.sched.set_swing(d.get("swing", 0.5))
            log.info("state restored from %s", self.state_file)
        except (OSError, ValueError) as e:
            log.warning("could not load %s: %s", self.state_file, e)

    def _schedule_save(self) -> None:
        if self._save_handle:
            self._save_handle.cancel()
        assert self.loop is not None
        self._save_handle = self.loop.call_later(1.0, self._save_now)

    def _save_now(self) -> None:
        d = {"bpm": self.sched.bpm, "swing": self.sched.swing, "tracks": self.pattern.to_dict()}
        tmp = self.state_file.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
            tmp.replace(self.state_file)
        except OSError as e:
            log.warning("could not save state: %s", e)

    # -- timecode editor ------------------------------------------------------------
    def tc_state(self) -> dict[str, Any]:
        return {"type": "tcState", "doc": self.tc.snapshot(),
                "commands": [{"name": c, "needsCue": n} for c, n in COMMANDS.items()],
                "faders": list(FADERS)}

    def _load_tc(self) -> None:
        if not self.tc_file.exists():
            return
        try:
            self.tc.replace(json.loads(self.tc_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("could not load %s: %s", self.tc_file, e)

    def _schedule_tc_save(self) -> None:
        if self._tc_save_handle:
            self._tc_save_handle.cancel()
        assert self.loop is not None
        self._tc_save_handle = self.loop.call_later(1.0, self._save_tc_now)

    def _save_tc_now(self) -> None:
        tmp = self.tc_file.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.tc.snapshot(), indent=1), encoding="utf-8")
            tmp.replace(self.tc_file)
        except OSError as e:
            log.warning("could not save timecode: %s", e)

    async def handle_tc(self, t: str, msg: dict[str, Any]) -> dict[str, Any] | None:
        if t == "tcGet":
            return self.tc_state()
        if t == "tcSet":
            self.tc.replace(msg["doc"])
            self._schedule_tc_save()
            return self.tc_state()
        try:
            if t == "tcList":
                items = await asyncio.to_thread(list_timecodes, self.control)
                return {"type": "tcList", "timecodes": items}
            if t == "tcLoad":
                slot = int(msg["slot"])
                doc = await asyncio.to_thread(export_timecode, self.control, slot)
                # executors carry their sequence number in the editor (needed for cue refs)
                seqs = {e.exec: e for e in self.executors}
                for tr in doc.tracks:
                    info = seqs.get(tr.exec)
                    if info:
                        tr.sequence = tr.sequence or info.sequence
                        tr.name = tr.name or info.name
                # grid settings and the reference audio live only in the editor: keep them
                cur = self.tc.snapshot()
                self.tc.replace(doc.to_dict() | {k: cur[k] for k in ("bpm", "offset", "audio")})
                self._schedule_tc_save()
                await self.broadcast({"type": "info", "message": f"Timecode {slot} chargé depuis la console"})
                return self.tc_state()
            if t == "tcUpload":
                doc = self.tc.doc
                await asyncio.to_thread(upload_timecode, self.control, doc)
                n = sum(len(tr.events) for tr in doc.tracks)
                return {"type": "info", "message": f"Envoyé dans Timecode {doc.slot} ({n} événements)"}
        except (ConnectionError, TimeoutError, RuntimeError, OSError) as e:
            raise ValueError(f"console : {e}") from e
        raise ValueError(f"unknown message type {t!r}")

    # -- sequence editor --------------------------------------------------------------
    def _on_console_line(self, line: str) -> None:
        """Reader thread of the control session: flag sequence changes made elsewhere
        (console GUI, other Telnet clients). The app's own commands are skipped."""
        if not line.startswith("Executing :"):
            return
        cmd = line[len("Executing :"):].strip()
        if sent_by((self.control, self.play), cmd):
            return
        change = classify_change(cmd, self.sq_execs)
        if change is not None:
            self._threadsafe(self._broadcast_nowait, {"type": "sqDirty", "cmd": cmd, **change})
            return
        # Any other command from the console means its pop-ups/editors are closed again
        # (a MA input pop-up is modal): the editor re-reads what was left pending.
        now = time.monotonic()
        if now - self._last_activity > 1.0:
            self._last_activity = now
            self._threadsafe(self._broadcast_nowait, {"type": "sqActivity", "cmd": cmd})

    def _templates(self) -> list[dict[str, str]]:
        """Command templates: templates.json if present (editable by the user), else defaults."""
        if self.templates_file.exists():
            try:
                items = json.loads(self.templates_file.read_text(encoding="utf-8"))
                return [{"name": str(t["name"]), "cmd": str(t["cmd"])} for t in items]
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.warning("could not load %s: %s", self.templates_file, e)
        return DEFAULT_TEMPLATES

    async def handle_sq(self, t: str, msg: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Sequence-editor messages. Returns (reply, broadcast_to_all)."""
        c = self.control
        mutating_macro = t.startswith("sqMacro") and t not in ("sqMacros", "sqMacroLines")
        if (t in ("sqSet", "sqLabel", "sqRun", "sqDelete") or mutating_macro) and self.last_delete:
            self.last_delete = None
            await self.broadcast({"type": "sqUndo", "available": None})
        try:
            if t == "sqInit":
                seqs = await asyncio.to_thread(list_sequences, c)
                lines = await asyncio.to_thread(c.request, "List Executor Thru", 8.0)
                macros = await asyncio.to_thread(list_macros, c)
                execs = parse_list(lines)
                self.sq_execs = {e.exec: e.sequence for e in execs if e.sequence}
                return {"type": "sqInit",
                        "sequences": [asdict(x) for x in seqs],
                        "executors": [asdict(e) for e in execs],
                        "macros": [asdict(m) for m in macros],
                        "templates": self._templates(),
                        "trigs": list(TRIGS), "modes": list(MODES),
                        "undo": self.last_delete}, False
            if t == "sqCues":
                seq = int(msg["seq"])
                cues = await asyncio.to_thread(read_cues, c, seq)
                return {"type": "sqCues", "seq": seq, "cues": [x.to_dict() for x in cues],
                        "purpose": msg.get("purpose", "view")}, False
            if t == "sqSet":
                seq = int(msg["seq"])
                numbers = [str(n) for n in msg["cues"]]
                field = str(msg["field"])
                shown = await asyncio.to_thread(apply_edit, c, seq, numbers, field, msg.get("value", ""))
                # no re-read: it would flood the console's command line feedback. An error
                # (e.g. cue deleted meanwhile) comes back from the Assign itself.
                return {"type": "sqPatch", "seq": seq, "cues": numbers, "field": field,
                        "value": shown}, True
            if t == "sqLabel":
                cmd = label_command(int(msg["seq"]), str(msg.get("name", "")))
                lines = await asyncio.to_thread(c.request, cmd, 6.0)
                err = next((x for x in lines if x.startswith(("Error", "WARNING, NO OBJECTS FOUND"))), None)
                if err:
                    raise RuntimeError(err)
                name = cmd.split('"')[1]
                return {"type": "sqSeqName", "seq": int(msg["seq"]), "name": name}, True
            if t == "sqDelete":
                seq = int(msg["seq"])
                numbers = [str(n) for n in msg["cues"]]
                await asyncio.to_thread(delete_cues, c, seq, numbers, bool(msg.get("cueOnly")))
                self.last_delete = {"seq": seq, "cues": numbers}
                # no re-read: the editor drops the rows itself (and keeps them for Oops)
                return {"type": "sqDeleted", "seq": seq, "cues": numbers, "undo": self.last_delete}, True
            if t == "sqOops":
                last = self.last_delete
                if not last:
                    raise RuntimeError("rien à annuler")
                what = await asyncio.to_thread(undo_delete, c, last["seq"])
                self.last_delete = None
                return {"type": "sqRestored", "seq": last["seq"], "cues": last["cues"], "what": what}, True
            if t.startswith("sqMacro"):
                return await self.handle_macro(t, msg)
            if t == "sqRun":
                cmd = str(msg["cmd"])
                lines = await asyncio.to_thread(run_command, c, cmd)
                return {"type": "sqRun", "cmd": cmd, "lines": lines}, False
        except (ConnectionError, TimeoutError, RuntimeError) as e:
            raise ValueError(f"console : {e}") from e
        raise ValueError(f"unknown message type {t!r}")

    async def handle_macro(self, t: str, msg: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Macro-editor messages (sqMacro*). Edits send only their own Assign/Label;
        adding or deleting lines re-reads the macro once (the console renumbers lines)."""
        c = self.control

        async def lines_of(m: int, to_all: bool) -> tuple[dict[str, Any], bool]:
            lines = await asyncio.to_thread(mc.read_lines, c, m)
            return {"type": "sqMacroLines", "macro": m, "lines": [x.to_dict() for x in lines]}, to_all

        if t == "sqMacros":
            macros = await asyncio.to_thread(list_macros, c)
            return {"type": "sqMacros", "macros": [asdict(m) for m in macros]}, False
        m = int(msg["macro"])
        if t == "sqMacroLines":
            return await lines_of(m, False)
        if t == "sqMacroSet":
            numbers = [int(x) for x in msg["lines"]]
            shown = await asyncio.to_thread(mc.apply_edit, c, m, numbers, str(msg["field"]), msg.get("value", ""))
            return {"type": "sqMacroPatch", "macro": m, "lines": numbers, "field": msg["field"],
                    "value": shown}, True
        if t == "sqMacroLabel":
            cmd = mc.label_command(m, str(msg.get("name", "")))
            await asyncio.to_thread(mc.send_all, c, [cmd])
            return {"type": "sqMacroName", "macro": m, "name": cmd.split('"')[1]}, True
        if t == "sqMacroAdd":
            cmds = mc.add_line_commands(m, int(msg.get("after", 0)), str(msg.get("cmd", "")))
            await asyncio.to_thread(mc.send_all, c, cmds)
            return await lines_of(m, True)
        if t == "sqMacroDelete":
            await asyncio.to_thread(mc.send_all, c, mc.delete_commands(m, msg["lines"]))
            return await lines_of(m, True)
        if t == "sqMacroCreate":
            await asyncio.to_thread(mc.send_all, c, [mc.create_command(m, str(msg.get("name", "")))])
            macros = await asyncio.to_thread(list_macros, c)
            return {"type": "sqMacros", "macros": [asdict(x) for x in macros], "select": m}, True
        if t == "sqMacroGo":
            await asyncio.to_thread(mc.send_all, c, [f"Go Macro {mc._macro(m)}"])
            return {"type": "sqMacroWent", "macro": m}, False
        raise ValueError(f"unknown message type {t!r}")

    # -- messages -------------------------------------------------------------------
    async def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Apply a client message. Returns a message to broadcast (or None)."""
        t = msg.get("type")
        p = self.pattern
        if t == "ping":
            return None
        if isinstance(t, str) and t.startswith("tc"):
            return await self.handle_tc(t, msg)
        if t == "setStep":
            target = StepTarget.from_dict(msg.get("target")) if msg.get("target") else None
            p.set_step(int(msg["track"]), int(msg["step"]), bool(msg["active"]), target)
        elif t == "resetSteps":
            p.reset_to_default(int(msg["track"]), [int(x) for x in msg["steps"]])
        elif t == "clearStep":
            p.clear_target(int(msg["track"]), int(msg["step"]))
        elif t == "paint":
            p.paint(int(msg["track"]), [int(s) for s in msg["steps"]], bool(msg["active"]))
        elif t == "setTrack":
            kw = {k: msg[k] for k in ("name", "muted", "soloed") if k in msg}
            if "defaultTarget" in msg:
                kw["default_target"] = msg["defaultTarget"]
            p.set_track(int(msg["track"]), **kw)
        elif t == "setBpm":
            self.sched.set_bpm(float(msg["bpm"]))
        elif t == "setSwing":
            self.sched.set_swing(float(msg["swing"]))
        elif t == "nudge":
            self.sched.set_nudge(1.0 + NUDGE * (1 if msg.get("dir", 1) > 0 else -1) if msg.get("active") else 1.0)
            return None
        elif t == "tap":
            self._tap()
        elif t == "resync":
            self.sched.resync()
        elif t == "transport":
            if msg.get("play"):
                self.sched.play()
            else:
                self.sched.stop()
                self.position = None
                self._release_all()
        elif t == "refreshExecutors":
            await self.refresh_executors()
            return None
        else:
            raise ValueError(f"unknown message type {t!r}")
        self._schedule_save()
        return self.state()

    def _tap(self) -> None:
        now = time.monotonic()
        if self.taps and now - self.taps[-1] > TAP_RESET_S:
            self.taps.clear()
        self.taps.append(now)
        self.taps = self.taps[-8:]
        if len(self.taps) >= 3:
            intervals = [b - a for a, b in zip(self.taps, self.taps[1:])]
            self.sched.set_bpm(round(60.0 / statistics.mean(intervals), 2))

    # -- http -------------------------------------------------------------------------
    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=10)
        await ws.prepare(request)
        self.clients.add(ws)
        await ws.send_str(json.dumps(self.state()))
        await ws.send_str(json.dumps(self.tc_state()))
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                msg: Any = {}
                try:
                    msg = json.loads(m.data)
                    if msg.get("type") == "ping":
                        await ws.send_str(json.dumps({"type": "pong", "t": msg.get("t")}))
                        continue
                    t = str(msg.get("type", ""))
                    if t.startswith("sq"):
                        out, to_all = await self.handle_sq(t, msg)
                        if to_all:
                            await self.broadcast(out)
                        else:
                            await ws.send_str(json.dumps(out))
                        continue
                    out = await self.handle(msg)
                    if out is not None:
                        await self.broadcast(out)
                except (ValueError, KeyError, TypeError) as e:
                    t = str(msg.get("type", "")) if isinstance(msg, dict) else ""
                    await ws.send_str(json.dumps({"type": "error", "message": str(e), "for": t}))
                    if t.startswith("sq"):
                        continue        # the editor re-reads the sequence itself
                    # undo the optimistic UI of whichever page sent it
                    await ws.send_str(json.dumps(self.tc_state() if t.startswith("tc") else self.state()))
        finally:
            self.clients.discard(ws)
        return ws


@web.middleware
async def no_cache(request: web.Request, handler):
    """Pages and scripts change with each app update: make browsers revalidate them."""
    resp = await handler(request)
    if request.path != "/ws":
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def build_app(cfg: dict[str, Any]) -> web.Application:
    core = App(cfg)
    app = web.Application(middlewares=[no_cache])
    app["core"] = core
    app.on_startup.append(core.startup)
    app.on_shutdown.append(core.shutdown)
    app.router.add_get("/ws", core.ws_handler)

    async def index(_r: web.Request) -> web.FileResponse:
        return web.FileResponse(WEB_DIR / "index.html")

    async def tc_page(_r: web.Request) -> web.FileResponse:
        return web.FileResponse(WEB_DIR / "timecode.html")

    async def seq_page(_r: web.Request) -> web.FileResponse:
        return web.FileResponse(WEB_DIR / "sequences.html")

    async def macro_page(_r: web.Request) -> web.FileResponse:
        return web.FileResponse(WEB_DIR / "macros.html")

    # Reference audio for the timecode editor: stored on the server so every device
    # (PC, tablet) sees the same file. The console never gets it.
    async def audio_put(request: web.Request) -> web.Response:
        try:
            name = safe_audio_name(request.query.get("name", ""))
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from e
        core.audio_dir.mkdir(parents=True, exist_ok=True)
        tmp = core.audio_dir / (name + ".part")
        size = 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.content.iter_chunked(1 << 16):
                    size += len(chunk)
                    if size > MAX_AUDIO_BYTES:
                        raise web.HTTPRequestEntityTooLarge(MAX_AUDIO_BYTES, size)
                    f.write(chunk)
            if size == 0:
                raise web.HTTPBadRequest(text="fichier vide")
            tmp.replace(core.audio_dir / name)
        finally:
            tmp.unlink(missing_ok=True)
        log.info("audio stored: %s (%d bytes)", name, size)
        return web.json_response({"name": name, "size": size})

    async def audio_get(request: web.Request) -> web.FileResponse:
        try:
            name = safe_audio_name(request.match_info["name"])
        except ValueError as e:
            raise web.HTTPNotFound() from e
        path = core.audio_dir / name
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    app.router.add_get("/", index)
    app.router.add_get("/tc", tc_page)
    app.router.add_get("/seq", seq_page)
    app.router.add_get("/macros", macro_page)
    app.router.add_post("/tc/audio", audio_put)
    app.router.add_get("/tc/audio/{name}", audio_get)
    app.router.add_static("/static/", WEB_DIR)
    return app
