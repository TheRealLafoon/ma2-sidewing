"""Pattern model: tracks, steps, targets, and the MA2 command each step sends."""

from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass, field
from typing import Any

STEPS = 16
ACTIONS = ("go", "goback", "goto", "toggle", "on", "off", "top", "flash", "temp")
# held actions: pressed on the step, released when the track stops holding them
HOLD_ACTIONS = ("flash", "temp")
EXEC_RE = re.compile(r"^\d+\.\d+$")


@dataclass
class StepTarget:
    exec: str
    action: str = "go"
    cue: float | None = None

    def validate(self) -> None:
        if not EXEC_RE.match(self.exec):
            raise ValueError(f"invalid executor {self.exec!r}")
        if self.action not in ACTIONS:
            raise ValueError(f"invalid action {self.action!r}")
        if self.action == "goto" and self.cue is None:
            raise ValueError("goto needs a cue")

    def command(self) -> str:
        e = self.exec
        return {
            "go": f"Go Executor {e}",
            "goback": f"GoBack Executor {e}",
            "goto": f"Goto Executor {e} Cue {_num(self.cue)}",
            "toggle": f"Toggle Executor {e}",
            "on": f"On Executor {e}",
            "off": f"Off Executor {e}",
            "top": f"Top Executor {e}",
            "flash": f"Flash Executor {e}",
            "temp": f"Temp Executor {e}",
        }[self.action]

    @property
    def held(self) -> bool:
        return self.action in HOLD_ACTIONS

    @staticmethod
    def from_dict(d: dict[str, Any] | None) -> "StepTarget | None":
        if not d:
            return None
        t = StepTarget(exec=str(d["exec"]), action=str(d.get("action", "go")), cue=d.get("cue"))
        if t.cue is not None:
            t.cue = float(t.cue)
        t.validate()
        return t


def release_command(press: str) -> str:
    """'Flash Executor 1.4' -> 'Flash Off Executor 1.4' (same for Temp)."""
    verb, rest = press.split(" ", 1)
    return f"{verb} Off {rest}"


def _num(x: float | None) -> str:
    if x is None:
        return ""
    return str(int(x)) if float(x).is_integer() else str(x)


@dataclass
class Step:
    active: bool = False
    target: StepTarget | None = None


@dataclass
class Track:
    index: int
    name: str
    muted: bool = False
    soloed: bool = False
    default_target: StepTarget | None = None
    steps: list[Step] = field(default_factory=lambda: [Step() for _ in range(STEPS)])


class Pattern:
    """Thread-safe pattern shared by the scheduler thread and the asyncio server."""

    def __init__(self, n_tracks: int = 4) -> None:
        self._lock = threading.Lock()
        self.tracks = [Track(index=i + 1, name=f"Track {i + 1}") for i in range(n_tracks)]

    # -- scheduler side -------------------------------------------------------
    def commands_for(self, step: int) -> list[str]:
        """MA2 commands to send for `step` (1..16), honouring mute/solo."""
        with self._lock:
            any_solo = any(t.soloed for t in self.tracks)
            cmds: list[str] = []
            for t in self.tracks:
                if t.muted or (any_solo and not t.soloed):
                    continue
                s = t.steps[step - 1]
                if s.active and s.target is not None:
                    c = s.target.command()
                    if c not in cmds:  # one Go per executor per step
                        cmds.append(c)
            return cmds

    def holds_for(self, step: int) -> set[str]:
        """Flash/Temp press commands that are held during `step` (mute/solo honoured)."""
        with self._lock:
            any_solo = any(t.soloed for t in self.tracks)
            return {
                s.target.command()
                for t in self.tracks
                if not (t.muted or (any_solo and not t.soloed))
                for s in [t.steps[step - 1]]
                if s.active and s.target is not None and s.target.held
            }

    # -- editing (server side) ------------------------------------------------
    def _track(self, track: int) -> Track:
        if not 1 <= track <= len(self.tracks):
            raise ValueError(f"no track {track}")
        return self.tracks[track - 1]

    def set_step(self, track: int, step: int, active: bool, target: StepTarget | None = None) -> None:
        if not 1 <= step <= STEPS:
            raise ValueError(f"no step {step}")
        with self._lock:
            t = self._track(track)
            s = t.steps[step - 1]
            if target is not None:
                s.target = target
            if active and s.target is None:
                if t.default_target is None:
                    raise ValueError(f"track {track} has no target: choose an executor first")
                s.target = StepTarget(**asdict(t.default_target))
            s.active = active

    def clear_target(self, track: int, step: int) -> None:
        with self._lock:
            s = self._track(track).steps[step - 1]
            s.active, s.target = False, None

    def paint(self, track: int, steps: list[int], active: bool) -> None:
        # validate everything first so a paint stroke is all-or-nothing
        with self._lock:
            t = self._track(track)
            for st in steps:
                if not 1 <= st <= STEPS:
                    raise ValueError(f"no step {st}")
                if active and t.steps[st - 1].target is None and t.default_target is None:
                    raise ValueError(f"track {track} has no target: choose an executor first")
        for st in steps:
            self.set_step(track, st, active)

    def reset_to_default(self, track: int, steps: list[int]) -> None:
        """Brush "step par défaut": active steps get a fresh copy of the track's default
        target, inactive ones forget theirs (they take the default when activated).
        The on/off state is unchanged."""
        with self._lock:
            t = self._track(track)
            for st in steps:
                if not 1 <= st <= STEPS:
                    raise ValueError(f"no step {st}")
            if t.default_target is None and any(t.steps[st - 1].active for st in steps):
                raise ValueError(f"track {track} has no target: choose an executor first")
            for st in steps:
                s = t.steps[st - 1]
                s.target = StepTarget(**asdict(t.default_target)) if s.active else None

    def set_track(self, track: int, **kw: Any) -> None:
        with self._lock:
            t = self._track(track)
            if "name" in kw:
                t.name = str(kw["name"])[:24] or t.name
            if "muted" in kw:
                t.muted = bool(kw["muted"])
            if "soloed" in kw:
                t.soloed = bool(kw["soloed"])
            if "default_target" in kw:
                t.default_target = StepTarget.from_dict(kw["default_target"])

    def load(self, tracks: list[dict[str, Any]]) -> None:
        """Restore from `to_dict()` output (unknown or invalid entries are skipped)."""
        with self._lock:
            for td in tracks:
                i = int(td.get("index", 0))
                if not 1 <= i <= len(self.tracks):
                    continue
                t = self.tracks[i - 1]
                t.name = str(td.get("name", t.name))[:24]
                t.muted = bool(td.get("muted", False))
                t.soloed = bool(td.get("soloed", False))
                try:
                    t.default_target = StepTarget.from_dict(td.get("defaultTarget"))
                except (ValueError, KeyError):
                    t.default_target = None
                for s, sd in zip(t.steps, td.get("steps", [])):
                    try:
                        s.target = StepTarget.from_dict(sd.get("target"))
                    except (ValueError, KeyError):
                        s.target = None
                    s.active = bool(sd.get("active")) and s.target is not None

    def to_dict(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "index": t.index,
                    "name": t.name,
                    "muted": t.muted,
                    "soloed": t.soloed,
                    "defaultTarget": asdict(t.default_target) if t.default_target else None,
                    "steps": [
                        {"active": s.active, "target": asdict(s.target) if s.target else None}
                        for s in t.steps
                    ],
                }
                for t in self.tracks
            ]
