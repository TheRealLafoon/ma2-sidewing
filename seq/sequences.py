"""Sequence editor: read sequences/cues from the console and build Assign/Label commands.

Pure Telnet, no Lua and no files, so it behaves the same on a real console and on onPC
(verified on onPC 3.9.60, 2026-12-13):

- `List Sequence`                       -> one row per sequence (No., Name, ..., "(n)" = cue count)
- `List Sequence S Cue`                 -> Number, MIB, Trig, TrigTime, Mode, ...
- `List Sequence S Cue Thru Part 0`     -> Name, Delay, Fade, OutDelay, OutFade, SnapPercent,
                                           CMDDelay, CMD, ..., Info, ...  (same order as above)

Columns are fixed-width and aligned on the header line, which the console widens to fit
the content, so values are sliced at the header's column starts.

Writes (no pop-up): `Assign Sequence S Cue 1 + 2 /fade=2`, `/outfade=infade` resets to "In",
`/snappercent=50`, `/trig=time`, `/mode=release`, `/cmd="..."` (a space clears it),
`/info="..."` replaces the note; names go through `Label Sequence S Cue C "name"`.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .telnet import ANSI_RE, PROMPT, ControlSession

CUE_NUM_RE = re.compile(r"^\d{1,4}(\.\d{1,3})?$")
COUNT_RE = re.compile(r"\((\d+)\)\s*$")
TRIGS = ("Go", "Time", "Follow", "BPM", "Sound")
MODES = ("Normal", "Assert", "XAssert", "Release")
TIME_FIELDS = {"fade": "fade", "delay": "delay", "outfade": "outfade", "outdelay": "outdelay",
               "cmddelay": "cmddelay", "trigtime": "trigtime"}
IN_DEFAULT = {"outfade": "infade", "outdelay": "indelay"}   # empty -> follow the In time
TEXT_FIELDS = {"cmd": "cmd", "info": "info"}
FIELDS = ("name", "trig", "mode", "snap", *TIME_FIELDS, *TEXT_FIELDS)


@dataclass
class SeqInfo:
    number: int
    name: str
    cues: int


@dataclass
class Cue:
    number: str
    name: str = ""
    trig: str = "Go"
    trigtime: str = ""
    mode: str = "Normal"
    mib: str = ""
    fade: str = "0"
    delay: str = "0"
    outfade: str = ""      # "" = InFade
    outdelay: str = ""     # "" = InDelay
    snap: str = "0"
    cmddelay: str = "0"
    cmd: str = ""
    info: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# -- parsing ---------------------------------------------------------------------------
def _clean(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_table(raw_lines: list[str], first_col: str, row_re: re.Pattern[str]) -> list[dict[str, str]]:
    """Slice the rows of a console table (raw Telnet lines, colour codes and leading spaces
    kept) at the column starts of its header line.

    The console pads each cell to the column width *counting the colour codes inside the
    cell* (CMD keywords are highlighted), while the codes between header cells are not
    counted. So the header is measured without codes and the rows are sliced with them."""
    header_i = next((i for i, line in enumerate(raw_lines)
                     if _clean(line).split()[:1] == [first_col]), None)
    if header_i is None:
        return []
    header = _clean(raw_lines[header_i])
    cols = [(m.group(0), m.start()) for m in re.finditer(r"\S+", header)]
    rows = []
    for raw in raw_lines[header_i + 1:]:
        if not row_re.match(_clean(raw).strip()):
            continue
        row = {}
        for i, (name, start) in enumerate(cols):
            end = cols[i + 1][1] if i + 1 < len(cols) else None
            row[name] = _clean(raw[start:end]).strip()
        rows.append(row)
    return rows


CUE_ROW = re.compile(r"^Cue\s+[\d.]+\s")
PART_ROW = re.compile(r"^Cue\s+\d+\s")


def parse_pool(lines: list[str], word: str) -> list[SeqInfo]:
    """Rows of `List Sequence` / `List Macro`: number, name, and the "(n)" child count."""
    out = []
    for row in parse_table(lines, "No.", re.compile(rf"^{word}\s+\d+\s")):
        if not row.get("No.", "").isdigit():
            continue
        m = None
        for value in row.values():
            m = COUNT_RE.search(value) or m
        out.append(SeqInfo(int(row["No."]), row.get("Name", ""), int(m.group(1)) if m else 0))
    return out


def _time(value: str, in_word: str | None = None) -> str:
    if in_word and value == in_word:
        return ""
    return value


def parse_cues(cue_lines: list[str], part_lines: list[str]) -> list[Cue]:
    cues = parse_table(cue_lines, "Number", CUE_ROW)
    parts = parse_table(part_lines, "Name", PART_ROW)
    if len(cues) != len(parts):
        raise RuntimeError(f"listes incohérentes ({len(cues)} cues, {len(parts)} parts)")
    out = []
    for c, p in zip(cues, parts):
        number = c.get("Number", "")
        name = p.get("Name", "")
        if name == f"Cue {number}":      # the console shows "Cue N" for an unnamed cue
            name = ""
        out.append(Cue(
            number=number,
            name=name,
            trig=c.get("Trig", "") or "Go",
            trigtime=c.get("TrigTime", ""),
            mode=c.get("Mode", "") or "Normal",
            mib=c.get("MIB", ""),
            fade=p.get("Fade", ""),
            delay=p.get("Delay", ""),
            outfade=_time(p.get("OutFade", ""), "InFade"),
            outdelay=_time(p.get("OutDelay", ""), "InDelay"),
            snap=p.get("SnapPercent", "").rstrip("%"),
            cmddelay=p.get("CMDDelay", ""),
            cmd=p.get("CMD", ""),
            info=p.get("Info", ""),
        ))
    return out


# -- console I/O ------------------------------------------------------------------------
def _check(lines: list[str], what: str, missing_is_error: bool = False) -> None:
    for line in lines:
        line = _clean(line).strip()
        # Label on a missing object only warns ("WARNING, NO OBJECTS FOUND FOR LABEL");
        # for a List it just means an empty pool
        if line.startswith("Error") or (missing_is_error and line.startswith("WARNING, NO OBJECTS FOUND")):
            raise RuntimeError(f"{what} : {line}")


def parse_sequences(lines: list[str]) -> list[SeqInfo]:
    return parse_pool(lines, "Sequ")


def list_sequences(control: ControlSession) -> list[SeqInfo]:
    lines = control.request_raw("List Sequence", 8.0)
    _check(lines, "List Sequence")
    return parse_sequences(lines)


def list_macros(control: ControlSession) -> list[SeqInfo]:
    lines = control.request_raw("List Macro", 8.0)
    _check(lines, "List Macro")
    return parse_pool(lines, "Macro")


def read_cues(control: ControlSession, seq: int) -> list[Cue]:
    cue_lines = control.request_raw(f"List Sequence {seq} Cue", 10.0)
    _check(cue_lines, f"Sequence {seq}")
    if not any(CUE_ROW.match(_clean(line).strip()) for line in cue_lines):
        return []
    part_lines = control.request_raw(f"List Sequence {seq} Cue Thru Part 0", 15.0)
    _check(part_lines, f"Sequence {seq}")
    return parse_cues(cue_lines, part_lines)


# -- edit commands ----------------------------------------------------------------------
def _num(value: str, lo: float = 0.0, hi: float = 36000.0) -> str:
    try:
        f = float(str(value).replace(",", "."))
    except ValueError:
        raise ValueError(f"nombre attendu : {value!r}") from None
    if not lo <= f <= hi:
        raise ValueError(f"hors limites ({lo:g}..{hi:g}) : {value!r}")
    return f"{f:g}"


def _text(value: str) -> str:
    s = str(value).replace('"', "'").replace("\\", "/").replace("\n", " ").strip()
    if len(s) > 250:
        raise ValueError("texte trop long (250 caractères max)")
    return s


def cue_list(numbers: list[str]) -> str:
    if not numbers:
        raise ValueError("aucune cue sélectionnée")
    for n in numbers:
        if not CUE_NUM_RE.match(str(n)):
            raise ValueError(f"numéro de cue invalide : {n!r}")
    return " + ".join(str(n) for n in numbers)


def edit_commands(seq: int, cues: list[str], field: str, value: str) -> list[str]:
    """Console commands that set `field` to `value` on the given cues of sequence `seq`."""
    return plan_edit(seq, cues, field, value)[0]


def plan_edit(seq: int, cues: list[str], field: str, value: str) -> tuple[list[str], str]:
    """(commands, value to display). The editor shows the display value without re-reading
    the sequence, so the console's command line only gets the Assign/Label itself."""
    seq = int(seq)
    if not 1 <= seq <= 9999:
        raise ValueError("numéro de séquence invalide")
    target = f"Sequence {seq} Cue {cue_list(cues)}"
    value = "" if value is None else str(value).strip()
    if field == "name":
        name = _text(value)
        return [f'Label Sequence {seq} Cue {c} "{name}"' for c in cues], name
    if field in TIME_FIELDS:
        if value == "":
            v, shown = IN_DEFAULT.get(field, "0"), ("" if field in IN_DEFAULT else "0")
        else:
            v = shown = _num(value)
        return [f"Assign {target} /{TIME_FIELDS[field]}={v}"], shown
    if field == "snap":
        v = _num(value or "0", 0, 100)
        return [f"Assign {target} /snappercent={v}"], v
    if field == "trig":
        t = next((x for x in TRIGS if x.lower() == value.lower()), None)
        if not t:
            raise ValueError(f"Trig inconnu : {value!r} ({', '.join(TRIGS)})")
        return [f"Assign {target} /trig={t.lower()}"], t
    if field == "mode":
        m = next((x for x in MODES if x.lower() == value.lower()), None)
        if not m:
            raise ValueError(f"Mode inconnu : {value!r} ({', '.join(MODES)})")
        return [f"Assign {target} /mode={m.lower()}"], m
    if field in TEXT_FIELDS:
        text = _text(value)
        # a space clears it ("" is ignored by the console)
        return [f'Assign {target} /{TEXT_FIELDS[field]}="{text or " "}"'], text
    raise ValueError(f"champ inconnu : {field!r}")


def label_command(seq: int, name: str) -> str:
    seq = int(seq)
    if not 1 <= seq <= 9999:
        raise ValueError("numéro de séquence invalide")
    name = _text(name)
    if not name:
        raise ValueError("nom vide")
    return f'Label Sequence {seq} "{name}"'


def apply_edit(control: ControlSession, seq: int, cues: list[str], field: str, value: str) -> str:
    """Send the edit (nothing else: no re-read). Returns the value to display."""
    cmds, shown = plan_edit(seq, cues, field, value)
    for cmd in cmds:
        _check(control.request(cmd, 6.0), cmd, missing_is_error=True)
    return shown


def delete_command(seq: int, cues: list[str], cue_only: bool) -> str:
    seq = int(seq)
    if not 1 <= seq <= 9999:
        raise ValueError("numéro de séquence invalide")
    return f"Delete Sequence {seq} Cue {cue_list(cues)}" + (" /cueonly" if cue_only else "")


def delete_cues(control: ControlSession, seq: int, cues: list[str], cue_only: bool) -> None:
    """Delete cues. Verified on onPC 3.9.60 (2026-12-13), with tracking on:
    - `/cueonly`: no pop-up; values the deleted cue brought are written into the next cue,
      so the following cues look the same on stage.
    - no option: pop-up "Choose delete method : 1 Normal / 2 Cue Only"; answering `1`
      deletes normally (its values stop tracking further).
    - `/cueonly=off` is NOT "normal": it behaved like cue only. Not used."""
    cmd = delete_command(seq, cues, cue_only)
    popup = lambda line: line == PROMPT or "Choose delete method" in line  # noqa: E731
    with control.lock:
        lines = control.exchange(cmd, 8.0, until=popup)
        if any("Choose delete method" in line for line in lines):
            lines += control.exchange("1", 8.0, expect_echo=False)   # 1 : Normal
    _check(lines, cmd, missing_is_error=True)


def undo_delete(control: ControlSession, seq: int) -> str:
    """Oops the app's last action, only if it is the delete of cues in `seq`.

    The Oops list belongs to the Telnet session (verified 2026-12-13: a new session of the
    same user has "nothing to undo"), so the console operator's own actions are never
    undone from here. Oops asks "Confirm Undo : Undo: Delete Sequ 9994 'name',Cue 2 'x'
    (0:00:02 ago)" with [1] Ok / 2 Cancel; the description is checked before answering.
    It restores the cue AND reverts what /cueonly copied into the next cue."""
    seq = int(seq)
    ask = lambda line: line == PROMPT or "Confirm Undo" in line  # noqa: E731
    with control.lock:
        lines = control.exchange("Oops", 6.0, until=ask)
        confirm = next((line for line in lines if "Confirm Undo" in line), None)
        if confirm is None:
            raise RuntimeError(" / ".join(_clean(x).strip() for x in lines) or "rien à annuler")
        # one cue: "Undo: Delete Sequ 9994 'name',Cue 2 'x'"
        # several: "Undo: Delete 2 Cue Objects (Sequ 9994 'name')"
        if not re.search(rf"Undo: Delete (?:Sequ {seq}\b|\d+ Cue Objects \(Sequ {seq}\b)", confirm):
            control.exchange("2", 6.0, expect_echo=False)             # 2 : Cancel
            raise RuntimeError("la dernière action de l'app n'est pas cette suppression ("
                               + confirm.split("Undo:", 1)[-1].strip() + ")")
        lines += control.exchange("1", 6.0, expect_echo=False)        # [1] : Ok
    if not any(line.startswith("Oopsed") for line in lines):
        raise RuntimeError("Oops non confirmé : " + " / ".join(lines[-2:]))
    return confirm.split("Undo:", 1)[-1].strip()


def run_command(control: ControlSession, cmd: str) -> list[str]:
    cmd = " ".join(str(cmd).split())
    if not cmd:
        raise ValueError("commande vide")
    if len(cmd) > 900:
        raise ValueError("commande trop longue")
    return control.request(cmd, 8.0)


# -- changes made elsewhere ---------------------------------------------------------------
# Every Telnet session sees "Executing : <cmd>" for what runs on the console, GUI included.
# Verified 2026-12-13: renaming a sequence in the GUI emits a bare `Label Sequence 9998` (no
# name), assigning it `Assign Executor 1.180`, opening its editor `Edit Executor 180`; edits
# inside the cue sheet (cue name, fade) emit NOTHING. So these lines are only a hint that
# something changed: the editor flags it, and re-reads only if the user wants that.
MUTATING_RE = re.compile(r"^(Label|Assign|Store|Delete|Copy|Move|Edit|Update|Insert|Import|"
                         r"Appearance|Oops|Undo|Renumber)\b", re.I)
SEQ_REF_RE = re.compile(r"\bSeq(?:uence|u)?\s+(\d+)(?:\s+Thru\s+(\d+))?", re.I)
AT_RE = re.compile(r"\bAt\s+(?:Seq(?:uence|u)?\s+)?(\d+)\b", re.I)
EXEC_REF_RE = re.compile(r"\bExec(?:utor)?\s+(\d+(?:\.\d+)?)", re.I)
CUE_REF_RE = re.compile(r"\bCue\b", re.I)


def classify_change(cmd: str, exec_to_seq: dict[str, int]) -> dict | None:
    """What a console command may have changed, for the sequence editor. None = nothing.
    Returns {"seqs": [...], "lists": bool, "all": bool}: `lists` = the sequence list or the
    executor assignments may differ, `all` = can't tell what changed."""
    cmd = " ".join(cmd.split())
    m = MUTATING_RE.match(cmd)
    if not m:
        return None
    verb = m.group(1).lower()
    seqs: set[int] = set()
    for a, b in SEQ_REF_RE.findall(cmd):
        lo, hi = int(a), int(b or a)
        seqs.update(range(lo, min(hi, lo + 200) + 1))
    if seqs and verb in ("copy", "move"):
        seqs.update(int(x) for x in AT_RE.findall(cmd))
    execs = EXEC_REF_RE.findall(cmd)
    for ex in execs:
        key = ex if "." in ex else f"1.{ex}"          # a bare number is on the current page
        if key in exec_to_seq:
            seqs.add(exec_to_seq[key])
    has_cue = bool(CUE_REF_RE.search(cmd))
    lists = bool(execs and verb in ("assign", "delete", "move", "copy", "store", "label")) or \
        bool(seqs and not has_cue and verb in ("label", "store", "delete", "copy", "move", "import"))
    # "open" commands: the GUI echoes them when its pop-up/editor OPENS, before the user
    # types anything (a GUI rename echoes `Label Sequence 9998` with no name, the cue sheet
    # `Edit Executor 180`). Re-reading right away gets the old content.
    pending = verb == "edit" or (verb == "label" and '"' not in cmd)
    if not seqs and not execs:
        if SEQ_REF_RE.search(cmd) is None and verb in ("oops", "undo", "import", "update"):
            return {"seqs": [], "lists": True, "all": True, "pending": False}
        return None if not has_cue else {"seqs": [], "lists": False, "all": True, "pending": pending}
    return {"seqs": sorted(seqs), "lists": lists, "all": False, "pending": pending}


# -- command templates -------------------------------------------------------------------
DEFAULT_TEMPLATES = [
    {"name": "Goto cue", "cmd": "Goto Cue {cue} Executor {exec}"},
    {"name": "Load cue", "cmd": "Load Cue {cue} Executor {exec}"},
    {"name": "Go executor", "cmd": "Go Executor {exec}"},
    {"name": "Off executor", "cmd": "Off Executor {exec}"},
    {"name": "Top executor", "cmd": "Top Executor {exec}"},
    {"name": "Fader executor", "cmd": "Executor {exec} At {niveau}"},
    {"name": "Macro", "cmd": "Go Macro {macro}"},
    {"name": "Variable", "cmd": "SetVar ${nom} = {valeur}"},
]
