"""Read/write files in the console's import/export folder over Telnet, using Lua.

The helper server does not run on the console, so it cannot touch the console's disk.
Instead each transfer is a series of self-contained `Lua "..."` commands (verified on
onPC 3.9.60, 2026-11-08):

- Lua's `io` library can read/write `gma.show.getvar('PATH')/importexport/`.
- `gma.feedback(text)` comes back on the Telnet session, *after* the command prompt.
- A command line holds ~1000 characters; `\\` and `"` are illegal inside it, so data
  travels hex-encoded, and Lua code uses single quotes only.
- Lua globals do not survive between commands: every command carries its own code.
- Lua runs asynchronously: send the next chunk only after the previous one is acked.
- One feedback line is cut at ~500 characters: read back in 400-hex-char chunks.

The Telnet user must be allowed to run Lua (guest is not).
"""

from __future__ import annotations

import itertools
import re

from .telnet import ControlSession

MAX_CMD = 940                 # stay clear of the ~1015 char command-line limit
READ_CHUNK = 400              # hex chars per feedback line (feedback is cut at ~500)
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_DIR = "gma.show.getvar('PATH')..'/importexport/"
_WRITE = ("local f=io.open(" + _DIR + "{name}','{mode}') if not f then gma.feedback('{tag}:ERR') return end "
          "f:write((('{hex}'):gsub('..',function(x) return string.char(tonumber(x,16)) end))) f:close() "
          "gma.feedback('{tag}:OK')")
_READ = ("local f=io.open(" + _DIR + "{name}','rb') if not f then gma.feedback('{tag}:ERR') return end "
         "local h=f:read('*a'):gsub('.',function(c) return string.format('%02x',c:byte()) end) f:close() "
         "for i=1,#h," + str(READ_CHUNK) + " do gma.feedback('{tag}:'..h:sub(i,i+" + str(READ_CHUNK - 1) + ")) end "
         "gma.feedback('{tag}:END')")
_seq = itertools.count(1)


def _lua(code: str) -> str:
    cmd = f'Lua "{code}"'
    if '"' in code or "\\" in code or len(cmd) > MAX_CMD:
        raise ValueError("Lua command not transferable")
    return cmd


def _check_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise ValueError(f"nom de fichier invalide : {name!r}")


def write_file(control: ControlSession, name: str, data: bytes, timeout: float = 5.0) -> None:
    """Write `data` to importexport/<name> on the console (overwrites)."""
    _check_name(name)
    tag = f"SQW{next(_seq)}"
    overhead = len(_lua(_WRITE.format(name=name, mode="ab", tag=tag, hex="")))
    chunk = (MAX_CMD - overhead) // 2 * 2
    h = data.hex() or ""
    pieces = [h[i:i + chunk] for i in range(0, len(h), chunk)] or [""]
    with control.lock:
        for i, piece in enumerate(pieces):
            cmd = _lua(_WRITE.format(name=name, mode="wb" if i == 0 else "ab", tag=tag, hex=piece))
            # no echo matching: the console's echo of a ~900-char line is not reliable, and
            # the unique tag already identifies the answer
            lines = control.exchange(cmd, timeout, expect_echo=False,
                                     until=lambda line: line in (f"{tag}:OK", f"{tag}:ERR"))
            if f"{tag}:ERR" in lines:
                raise RuntimeError(f"la console ne peut pas écrire {name}")


def read_file(control: ControlSession, name: str, timeout: float = 15.0) -> bytes:
    """Return the content of importexport/<name> on the console."""
    _check_name(name)
    tag = f"SQR{next(_seq)}"
    with control.lock:
        lines = control.exchange(_lua(_READ.format(name=name, tag=tag)), timeout, expect_echo=False,
                                 until=lambda line: line in (f"{tag}:END", f"{tag}:ERR"))
    if f"{tag}:ERR" in lines:
        raise FileNotFoundError(f"{name} introuvable sur la console")
    prefix = f"{tag}:"
    hexs = "".join(line[len(prefix):] for line in lines
                   if line.startswith(prefix) and line != f"{tag}:END")
    return bytes.fromhex(hexs)
