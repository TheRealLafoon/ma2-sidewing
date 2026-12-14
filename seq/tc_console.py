"""Timecode transfer between the editor and the console (control session, blocking).

Works with a remote console (real grandMA2 or onPC elsewhere): the XML travels over
Telnet through Lua (see ma_files.py) into the console's own import/export folder,
then the console's Export/Import commands do the rest.
"""

from __future__ import annotations

import re

from .ma_files import read_file, write_file
from .telnet import PROMPT, ControlSession
from .timecode import TcDoc, from_xml, to_xml

EXPORT_NAME = "seqapp_tc_export"
UPLOAD_NAME = "seqapp_tc_upload"
LIST_RE = re.compile(r"^Timecode\s+(\d+)\s+(.*?)\s{2,}")


def _check(lines: list[str], what: str) -> None:
    for line in lines:
        if line.startswith("Error"):
            raise RuntimeError(f"{what} : {line}")


def list_timecodes(control: ControlSession) -> list[dict]:
    lines = control.request("List Timecode", 4.0)
    _check(lines, "List Timecode")
    out = []
    for line in lines:
        m = LIST_RE.match(line)
        if m:
            out.append({"slot": int(m.group(1)), "name": m.group(2).strip()})
    return out


def export_timecode(control: ControlSession, slot: int) -> TcDoc:
    names = {t["slot"]: t["name"] for t in list_timecodes(control)}
    if slot not in names:
        raise RuntimeError(f"Timecode {slot} n'existe pas sur la console")
    lines = control.request(f'Export Timecode {slot} "{EXPORT_NAME}" /overwrite', 6.0)
    _check(lines, f"Export Timecode {slot}")
    data = read_file(control, f"{EXPORT_NAME}.xml")
    doc = from_xml(data.decode("utf-8"), slot=slot)
    doc.name = names[slot]
    return doc


def upload_timecode(control: ControlSession, doc: TcDoc) -> list[str]:
    """Send the XML to the console and import it at Timecode <doc.slot>, overwriting it."""
    write_file(control, f"{UPLOAD_NAME}.xml", to_xml(doc).encode("utf-8"))
    confirm = lambda line: line == PROMPT or line.startswith("Overwrite Confirmation")  # noqa: E731
    with control.lock:
        lines = control.exchange(f'Import "{UPLOAD_NAME}" At Timecode {doc.slot}', 8.0, until=confirm)
        if any(line.startswith("Overwrite Confirmation") for line in lines):
            lines += control.exchange("1", 8.0, expect_echo=False)  # [1]: Overwrite
    _check(lines, "Import")
    if not any("imported" in line for line in lines):
        raise RuntimeError("import non confirmé par la console : " + " / ".join(lines[-3:]))
    name = doc.name.replace('"', "'").replace("\\", "/")
    lines += control.request(f'Label Timecode {doc.slot} "{name}"', 4.0)
    return lines
