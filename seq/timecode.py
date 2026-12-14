"""Timecode documents for the editor: model + grandMA2 XML import/export.

Independent of the step sequencer: the editor builds a timecode, the console plays it.

Format facts (grandMA2 onPC 3.9.60, verified 2026-11-07):
- Event `time` is an integer count of 1/30 s frames, whatever the TC's TimeUnit setting;
  fractional values are truncated on import. A missing `time` means 0.
- Track target: `<Object><No>30</No><No>1</No><No>page</No><No>exec</No></Object>`
  (ExecutorPages / Global / page / executor number).
- Cue reference: `<Cue><No>1</No><No>sequence</No><No>cue</No></Cue>`.
- `command` values accepted on import: see COMMANDS. Unknown ones are silently dropped.
- `lenght` (sic) is the TC length in frames.
- Fader curves are extra sub-tracks: `<SubTrack fader_command="Master">` holding
  `<Event time=".." fader_level="0..1" />`; only Master, Rate, Speed and Temp survive import.
"""

from __future__ import annotations

import re
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import quoteattr

FPS = 30
NS = "http://schemas.malighting.de/grandma2/xml/MA"

# XML command -> needs a cue. Only commands verified to survive an import are listed.
COMMANDS: dict[str, bool] = {
    "Go": False,
    "Go Back": False,
    "Goto": True,
    "Toggle": False,
    "On": False,
    "Off": False,
    "Top": False,
    "Pause": False,
    "Kill": False,
    "Fix": False,
    "Rate1": False,
    "Flash On": False,
    "Temp": False,
    "Swop": False,
    "Learn": False,
    "Select": False,
    "Load": True,
}
# `fader_command` values a fader sub-track keeps on import (verified 2026-11-08; X, XA, XB,
# Crossfade, Fader, Level… are turned into empty sub-tracks).
FADERS = ("Master", "Rate", "Speed", "Temp")
_CMD_LOOKUP = {re.sub(r"\s+", "", c).casefold(): c for c in COMMANDS}
EXEC_RE = re.compile(r"^(\d+)\.(\d+)$")


def normalize_command(cmd: str) -> str:
    c = _CMD_LOOKUP.get(re.sub(r"\s+", "", cmd).casefold())
    if c is None:
        raise ValueError(f"action non supportée par le timecode : {cmd!r}")
    return c


def to_frames(seconds: float) -> int:
    return max(0, round(seconds * FPS))


@dataclass
class TcEvent:
    time: float                 # seconds, snapped to whole frames
    command: str = "Go"
    cue: int | None = None

    def validate(self) -> None:
        self.command = normalize_command(self.command)
        if self.time < 0:
            raise ValueError("temps négatif")
        self.time = to_frames(self.time) / FPS
        if COMMANDS[self.command]:
            if self.cue is None or int(self.cue) < 0:
                raise ValueError(f"{self.command} demande un numéro de cue")
            self.cue = int(self.cue)
        elif self.cue is not None:
            self.cue = int(self.cue)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"time": self.time, "command": self.command}
        if self.cue is not None:
            d["cue"] = self.cue
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TcEvent:
        cue = d.get("cue")
        ev = cls(time=float(d["time"]), command=str(d.get("command", "Go")),
                 cue=None if cue in (None, "") else int(cue))
        ev.validate()
        return ev


@dataclass
class TcPoint:
    time: float                 # seconds, snapped to whole frames
    level: float                # 0..1; the console ramps linearly between points

    def validate(self) -> None:
        if self.time < 0:
            raise ValueError("temps négatif")
        self.time = to_frames(self.time) / FPS
        self.level = round(min(1.0, max(0.0, float(self.level))), 4)


@dataclass
class TcFader:
    """A fader sub-track (`<SubTrack fader_command="Master">`): a level curve over time."""
    command: str = "Master"
    points: list[TcPoint] = field(default_factory=list)

    def validate(self) -> None:
        if self.command not in FADERS:
            raise ValueError(f"fader non supporté par le timecode : {self.command!r}")
        for p in self.points:
            p.validate()
        self.points.sort(key=lambda p: p.time)

    def to_dict(self) -> dict[str, Any]:
        return {"command": self.command, "points": [{"time": p.time, "level": p.level} for p in self.points]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TcFader:
        f = cls(command=str(d.get("command", "Master")),
                points=[TcPoint(float(p["time"]), float(p["level"])) for p in d.get("points", [])])
        f.validate()
        return f


@dataclass
class TcTrack:
    exec: str                   # "1.20"
    name: str = ""
    sequence: int | None = None  # needed for cue references
    events: list[TcEvent] = field(default_factory=list)
    faders: list[TcFader] = field(default_factory=list)

    def validate(self) -> None:
        if not EXEC_RE.match(self.exec):
            raise ValueError(f"executor invalide : {self.exec!r}")
        for e in self.events:
            e.validate()
            if e.cue is not None and self.sequence is None:
                raise ValueError(f"executor {self.exec} : séquence inconnue, cue impossible")
        self.events.sort(key=lambda e: e.time)
        seen = set()
        for f in self.faders:
            f.validate()
            if f.command in seen:
                raise ValueError(f"executor {self.exec} : fader {f.command} en double")
            seen.add(f.command)

    def to_dict(self) -> dict[str, Any]:
        return {"exec": self.exec, "name": self.name, "sequence": self.sequence,
                "events": [e.to_dict() for e in self.events],
                "faders": [f.to_dict() for f in self.faders]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TcTrack:
        seq = d.get("sequence")
        t = cls(exec=str(d["exec"]), name=str(d.get("name", "")),
                sequence=None if seq in (None, "") else int(seq),
                events=[TcEvent.from_dict(e) for e in d.get("events", [])],
                faders=[TcFader.from_dict(f) for f in d.get("faders", [])])
        t.validate()
        return t


AUDIO_EXT = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".aif", ".aiff", ".opus")
AUDIO_NAME_RE = re.compile(r"^[A-Za-z0-9_(][A-Za-z0-9 _.()\-]{0,98}$")
MAX_MARKERS = 5000


def safe_audio_name(raw: str) -> str:
    """Turn an uploaded file name into a safe name inside the audio folder."""
    base = re.split(r"[\\/]", raw)[-1].strip()
    base = re.sub(r"[^A-Za-z0-9 _.()\-]", "_", base)[-99:].lstrip(" .-")
    if not base.lower().endswith(AUDIO_EXT) or not AUDIO_NAME_RE.match(base):
        raise ValueError(f"fichier audio non supporté : {raw!r}")
    return base


@dataclass
class TcAudio:
    """Reference audio for the editor only: never sent to the console.

    `markers` are the kept (yellow) markers, in seconds from the start of the audio file;
    `offset` is where the file starts on the timecode timeline.
    """
    name: str
    offset: float = 0.0
    sensitivity: float = 0.5
    markers: list[float] = field(default_factory=list)

    def validate(self) -> None:
        if not AUDIO_NAME_RE.match(self.name) or not self.name.lower().endswith(AUDIO_EXT):
            raise ValueError(f"nom de fichier audio invalide : {self.name!r}")
        self.offset = min(36000.0, max(-36000.0, float(self.offset)))
        self.sensitivity = min(1.0, max(0.0, float(self.sensitivity)))
        self.markers = sorted({round(float(m), 4) for m in self.markers if float(m) >= 0})[:MAX_MARKERS]

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "offset": self.offset, "sensitivity": self.sensitivity,
                "markers": self.markers}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TcAudio:
        a = cls(name=str(d["name"]), offset=float(d.get("offset", 0)),
                sensitivity=float(d.get("sensitivity", 0.5)), markers=list(d.get("markers", [])))
        a.validate()
        return a


@dataclass
class TcDoc:
    name: str = "Timecode"
    length: float = 60.0        # seconds
    bpm: float = 120.0          # editor grid only, not stored in the console
    offset: float = 0.0         # editor grid: time of bar 1, seconds
    slot: int = 1               # target Timecode pool number
    tracks: list[TcTrack] = field(default_factory=list)
    audio: TcAudio | None = None  # editor-only reference track

    def validate(self) -> None:
        if not 20 <= self.bpm <= 300:
            raise ValueError("BPM hors limites (20–300)")
        if self.slot < 1:
            raise ValueError("numéro de timecode invalide")
        if self.audio is not None:
            self.audio.validate()
        for t in self.tracks:
            t.validate()
        times = [e.time for t in self.tracks for e in t.events]
        times += [p.time for t in self.tracks for f in t.faders for p in f.points]
        self.length = max(self.length, max(times, default=0.0) + 1.0)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "length": self.length, "bpm": self.bpm, "offset": self.offset,
                "slot": self.slot, "tracks": [t.to_dict() for t in self.tracks],
                "audio": self.audio.to_dict() if self.audio else None}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TcDoc:
        doc = cls(name=str(d.get("name", "Timecode")), length=float(d.get("length", 60)),
                  bpm=float(d.get("bpm", 120)), offset=float(d.get("offset", 0)),
                  slot=int(d.get("slot", 1)),
                  tracks=[TcTrack.from_dict(t) for t in d.get("tracks", [])],
                  audio=TcAudio.from_dict(d["audio"]) if d.get("audio") else None)
        doc.validate()
        return doc


# -- XML ------------------------------------------------------------------------------

def to_xml(doc: TcDoc) -> str:
    doc.validate()
    out = [
        '<?xml version="1.0" encoding="utf-8"?>\n',
        f'<MA xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns="{NS}" '
        f'xsi:schemaLocation="{NS} http://schemas.malighting.de/grandma2/xml/3.9.60/MA.xsd" '
        'major_vers="3" minor_vers="9" stream_vers="60">\n',
        f'\t<Timecode index="0" lenght="{to_frames(doc.length)}" play_mode="Play">\n',
    ]
    for ti, t in enumerate(doc.tracks):
        page, ex = EXEC_RE.match(t.exec).groups()  # type: ignore[union-attr]
        label = f"{t.name} {t.exec}".strip()
        out.append(f'\t\t<Track index="{ti}" active="true" expanded="true">\n')
        out.append(f"\t\t\t<Object name={quoteattr(label)}>\n")
        out += [f"\t\t\t\t<No>{n}</No>\n" for n in (30, 1, page, ex)]
        out.append("\t\t\t</Object>\n\t\t\t<SubTrack index=\"0\">\n")
        for ei, e in enumerate(t.events):
            f = to_frames(e.time)
            time_attr = f' time="{f}"' if f else ""
            head = f'\t\t\t\t<Event index="{ei}"{time_attr} command={quoteattr(e.command)} pressed="true"'
            if e.cue is not None and t.sequence is not None:
                out.append(head + ">\n\t\t\t\t\t<Cue>\n")
                out += [f"\t\t\t\t\t\t<No>{n}</No>\n" for n in (1, t.sequence, e.cue)]
                out.append("\t\t\t\t\t</Cue>\n\t\t\t\t</Event>\n")
            else:
                out.append(head + " />\n")
        out.append("\t\t\t</SubTrack>\n")
        for fi, fd in enumerate(t.faders, start=1):
            out.append(f'\t\t\t<SubTrack index="{fi}" fader_command={quoteattr(fd.command)}>\n')
            for pi, p in enumerate(fd.points):
                f = to_frames(p.time)
                time_attr = f' time="{f}"' if f else ""
                out.append(f'\t\t\t\t<Event index="{pi}"{time_attr} fader_level="{p.level:g}" />\n')
            out.append("\t\t\t</SubTrack>\n")
        out.append("\t\t</Track>\n")
    out.append("\t</Timecode>\n</MA>\n")
    return "".join(out)


def _nos(el: ET.Element | None) -> list[int]:
    if el is None:
        return []
    return [int(n.text or 0) for n in el.findall(f"{{{NS}}}No")]


def from_xml(text: str, slot: int = 1) -> TcDoc:
    """Parse a console export. Command sub-tracks are merged into `events`; fader
    sub-tracks (Master/Rate/Speed/Temp) become `faders`; unknown commands are skipped."""
    root = ET.fromstring(text)
    tc = root.find(f"{{{NS}}}Timecode")
    if tc is None:
        raise ValueError("pas de Timecode dans le fichier")
    doc = TcDoc(slot=slot, length=int(tc.get("lenght", 0)) / FPS)
    for tr in tc.findall(f"{{{NS}}}Track"):
        obj = tr.find(f"{{{NS}}}Object")
        nos = _nos(obj)
        if len(nos) != 4 or nos[0] != 30:
            continue  # not an executor track
        exec_no = f"{nos[2]}.{nos[3]}"
        name = (obj.get("name", "") if obj is not None else "").removesuffix(exec_no).strip()
        track = TcTrack(exec=exec_no, name=name)
        for sub in tr.findall(f"{{{NS}}}SubTrack"):
            fader_cmd = sub.get("fader_command")
            if fader_cmd is not None:
                # fader curve; console exports also carry a meaningless `command` here
                if fader_cmd not in FADERS or any(f.command == fader_cmd for f in track.faders):
                    continue
                pts = [TcPoint(int(ev.get("time", 0)) / FPS, float(ev.get("fader_level", 0)))
                       for ev in sub.findall(f"{{{NS}}}Event")]
                track.faders.append(TcFader(fader_cmd, pts))
                continue
            for ev in sub.findall(f"{{{NS}}}Event"):
                try:
                    cmd = normalize_command(ev.get("command", ""))
                except ValueError:
                    continue
                cue_nos = _nos(ev.find(f"{{{NS}}}Cue"))
                cue = None
                if len(cue_nos) == 3:
                    track.sequence = track.sequence or cue_nos[1]
                    cue = cue_nos[2]
                track.events.append(TcEvent(time=int(ev.get("time", 0)) / FPS, command=cmd, cue=cue))
        doc.tracks.append(track)
    doc.validate()
    return doc


class TcStore:
    """Thread-safe holder of the current editor document."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.doc = TcDoc()

    def replace(self, d: dict[str, Any]) -> TcDoc:
        doc = TcDoc.from_dict(d)  # validates before swapping
        with self._lock:
            self.doc = doc
        return doc

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.doc.to_dict()
