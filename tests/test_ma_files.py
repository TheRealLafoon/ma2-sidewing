import os
import re
import threading

import pytest

from seq import ma_files
from seq.ma_files import MAX_CMD, read_file, write_file

WRITE_RE = re.compile(r"importexport/(?P<name>[^']+)','(?P<mode>wb|ab)'\).*?gma\.feedback\('(?P<tag>\w+):ERR'\)"
                      r".*?\(\('(?P<hex>[0-9a-f]*)'\)")
READ_RE = re.compile(r"importexport/(?P<name>[^']+)','rb'\).*?gma\.feedback\('(?P<tag>\w+):ERR'\)")


class FakeConsole:
    """Plays the console + Lua side of ma_files' commands."""

    def __init__(self):
        self.lock = threading.Lock()
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []

    def exchange(self, cmd, timeout=6.0, expect_echo=True, until=None):
        assert self.lock.locked()
        assert len(cmd) <= MAX_CMD and "\\" not in cmd and cmd.count('"') == 2
        self.commands.append(cmd)
        if m := READ_RE.search(cmd):
            tag = m["tag"]
            if m["name"] not in self.files:
                return [f"{tag}:ERR"]
            h = self.files[m["name"]].hex()
            return ["Executing : x"] + [f"{tag}:{h[i:i + 400]}" for i in range(0, len(h), 400)] + [f"{tag}:END"]
        m = WRITE_RE.search(cmd)
        assert m, cmd
        data = bytes.fromhex(m["hex"])
        self.files[m["name"]] = (b"" if m["mode"] == "wb" else self.files.get(m["name"], b"")) + data
        return [f"{m['tag']}:OK"]


@pytest.mark.parametrize("size", [0, 1, 373, 374, 375, 5000, 30000])
def test_roundtrip_any_size(size):
    con = FakeConsole()
    data = os.urandom(size)
    write_file(con, "a.xml", data)
    assert con.files["a.xml"] == data
    assert read_file(con, "a.xml") == data
    assert con.commands[0].startswith('Lua "') and "'wb'" in con.commands[0]
    assert all("'ab'" in c for c in con.commands[1:-1])


def test_read_missing_file():
    with pytest.raises(FileNotFoundError):
        read_file(FakeConsole(), "nope.xml")


def test_write_error_is_raised():
    con = FakeConsole()
    con.exchange = lambda cmd, *a, **k: [re.search(r"'(\w+):ERR'", cmd)[1] + ":ERR"]
    with pytest.raises(RuntimeError):
        write_file(con, "a.xml", b"x")


@pytest.mark.parametrize("name", ["../x", "a b.xml", 'a".xml', "a\\b", ""])
def test_bad_names_rejected(name):
    with pytest.raises(ValueError):
        write_file(FakeConsole(), name, b"x")


def test_lua_guard():
    with pytest.raises(ValueError):
        ma_files._lua("gma.feedback(\"x\")")
    with pytest.raises(ValueError):
        ma_files._lua("x" * MAX_CMD)
