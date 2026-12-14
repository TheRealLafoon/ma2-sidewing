"""Macro editor: read and edit grandMA2 macros over Telnet (pure command line, no Lua).

Syntax verified on onPC 3.9.60 (2026-12-13), macro pool 1:
  List Macro                        -> No. Name CLI Timing Info (n = line count)
  List Macro 1.M.1 Thru             -> Line rows: No. CMD Wait Info Disabled
  Store Macro M "name"              -> new macro
  Store Macro 1.M.L                 -> new (empty) line L
  Assign Macro 1.M.L /cmd="..." /info="..." /wait=0.5|"Go"|"Follow" /disabled=yes|no
  Label Macro M "name"
  Delete Macro 1.M.L                -> no pop-up; the following lines are renumbered
  Go Macro M
A '"' cannot go inside /cmd="..." (it becomes "'", which the console keeps as such).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .sequences import _check, _clean, _num, _text, parse_table
from .telnet import ControlSession

LINE_ROW = re.compile(r"^Line\s+\d+\s")
WAITS = ("Follow", "Go")
FIELDS = ("cmd", "info", "wait", "disabled")


@dataclass
class MacroLine:
    line: int
    cmd: str
    wait: str        # "Follow", "Go" or seconds
    info: str
    disabled: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _macro(n) -> int:
    n = int(n)
    if not 1 <= n <= 10000:
        raise ValueError(f"macro {n} invalide")
    return n


def _lines(lines) -> list[int]:
    out = sorted({int(x) for x in lines})
    if not out or out[0] < 1:
        raise ValueError("lignes invalides")
    return out


def parse_lines(raw_lines: list[str]) -> list[MacroLine]:
    out = []
    for row in parse_table(raw_lines, "No.", LINE_ROW):
        if not row.get("No.", "").isdigit():
            continue
        out.append(MacroLine(
            line=int(row["No."]),
            cmd=row.get("CMD", ""),
            wait=row.get("Wait", "") or "Follow",
            info=row.get("Info", ""),
            disabled=row.get("Disabled", "").lower() == "yes",
        ))
    return out


def read_lines(control: ControlSession, macro: int) -> list[MacroLine]:
    macro = _macro(macro)
    lines = control.request_raw(f"List Macro 1.{macro}.1 Thru", 8.0)
    _check(lines, "List Macro")            # an empty macro only warns: no lines
    return parse_lines(lines)


def _wait(value: str) -> tuple[str, str]:
    v = str(value).strip()
    for w in WAITS:
        if v.lower() == w.lower():
            return f'"{w}"', w
    if v == "":
        return '"Follow"', "Follow"
    n = _num(v, 0.0, 3600.0)
    return n, n


def plan_edit(macro: int, lines: list, field: str, value) -> tuple[list[str], object]:
    """Commands for one field on some lines, and the value to display."""
    macro, lines = _macro(macro), _lines(lines)
    if field in ("cmd", "info"):
        text = _text(value)
        arg, shown = f'"{text or " "}"', text          # a space clears the field
    elif field == "wait":
        arg, shown = _wait(value)
    elif field == "disabled":
        on = value in (True, "true", "yes", "1", 1)
        arg, shown = ("yes" if on else "no"), on
    else:
        raise ValueError(f"champ {field!r} inconnu")
    return [f"Assign Macro 1.{macro}.{ln} /{field}={arg}" for ln in lines], shown


def apply_edit(control: ControlSession, macro: int, lines: list, field: str, value):
    cmds, shown = plan_edit(macro, lines, field, value)
    for cmd in cmds:
        _check(control.request(cmd, 6.0), cmd, missing_is_error=True)
    return shown


def label_command(macro: int, name: str) -> str:
    name = _text(name)
    if not name:
        raise ValueError("nom vide")
    return f'Label Macro {_macro(macro)} "{name}"'


def add_line_commands(macro: int, after: int, cmd: str) -> list[str]:
    """Append line `after + 1` (new lines only go at the end: Store on an existing line
    is not an insert)."""
    macro, ln = _macro(macro), int(after) + 1
    cmds = [f"Store Macro 1.{macro}.{ln}"]
    text = _text(cmd)
    if text:
        cmds.append(f'Assign Macro 1.{macro}.{ln} /cmd="{text}"')
    return cmds


def delete_commands(macro: int, lines: list) -> list[str]:
    # the console renumbers the following lines: delete from the last one up
    macro = _macro(macro)
    return [f"Delete Macro 1.{macro}.{ln}" for ln in reversed(_lines(lines))]


def create_command(macro: int, name: str) -> str:
    name = _text(name) or "Macro"
    return f'Store Macro {_macro(macro)} "{name}"'


def send_all(control: ControlSession, cmds: list[str]) -> None:
    for cmd in cmds:
        _check(control.request(cmd, 6.0), cmd, missing_is_error=True)


__all__ = ["MacroLine", "parse_lines", "read_lines", "plan_edit", "apply_edit", "label_command",
           "add_line_commands", "delete_commands", "create_command", "send_all", "_clean"]
