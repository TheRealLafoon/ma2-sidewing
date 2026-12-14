"""Sequence editor: parsing of real console output (onPC 3.9.60) and command building."""

from pathlib import Path

import pytest

from seq.sequences import edit_commands, label_command, parse_cues, parse_pool, parse_sequences
from seq.telnet import PROMPT, LineSplitter


FIX = Path(__file__).parent / "fixtures"


def raw_lines(name: str) -> list[str]:
    """Raw lines of a captured console answer, as ControlSession.request_raw returns them."""
    pairs = LineSplitter().feed_pairs((FIX / f"{name}.txt").read_bytes())
    return [raw for clean, raw in pairs if clean != PROMPT and not clean.startswith("Executing")]


def test_splitter_keeps_clean_lines():
    sp = LineSplitter()
    pairs = sp.feed_pairs(b"[Cue]>Executing : \x1b[32mGo\x1b[37m 1\n\r  a  b\n\r[Cue]>")
    assert [c for c, _ in pairs] == [PROMPT, "Executing : Go 1", "a  b", PROMPT]
    assert pairs[2][1] == "  a  b"


def test_parse_sequences():
    seqs = parse_sequences(raw_lines("seq_list"))
    got = {s.number: (s.name, s.cues) for s in seqs}
    assert got[6] == ("color and dimmer", 2)
    assert got[9997] == ("sauvegarde programmeur", 1)
    assert got[9998] == ("probe", 4)


def test_parse_macros():
    assert [(m.number, m.name) for m in parse_pool(raw_lines("macro_list"), "Macro")] == [(1, "test macro")]


def test_parse_cues():
    cues = parse_cues(raw_lines("cue_list"), raw_lines("part_list"))
    assert [c.number for c in cues] == ["1", "1.5", "2", "3"]
    c1, half, c2, c3 = cues
    assert (c1.name, c1.fade, c1.delay, c1.cmd, c1.cmddelay, c1.info) == (
        "", "2.50", "1", "Go Executor 1.1", "0.20", "note test")
    assert (c1.outfade, c1.outdelay) == ("", "")
    assert half.name == "demi"
    assert (c2.trig, c2.trigtime, c2.mode, c2.info) == ("Time", "4", "Release", "second")
    assert (c3.trig, c3.mib, c3.snap) == ("Follow", "Early", "50.00")


def test_parse_cues_mismatch():
    with pytest.raises(RuntimeError):
        parse_cues(raw_lines("cue_list"), raw_lines("part_list")[:3])


def test_edit_commands():
    assert edit_commands(5, ["1", "1.5"], "fade", "2,5") == ["Assign Sequence 5 Cue 1 + 1.5 /fade=2.5"]
    assert edit_commands(5, ["2"], "outfade", "") == ["Assign Sequence 5 Cue 2 /outfade=infade"]
    assert edit_commands(5, ["2"], "delay", "") == ["Assign Sequence 5 Cue 2 /delay=0"]
    assert edit_commands(5, ["2"], "cmd", "") == ['Assign Sequence 5 Cue 2 /cmd=" "']
    assert edit_commands(5, ["2"], "cmd", 'Go "x"') == ["Assign Sequence 5 Cue 2 /cmd=\"Go 'x'\""]
    assert edit_commands(5, ["2"], "trig", "follow") == ["Assign Sequence 5 Cue 2 /trig=follow"]
    assert edit_commands(5, ["2"], "snap", "50") == ["Assign Sequence 5 Cue 2 /snappercent=50"]
    assert edit_commands(5, ["1", "2"], "name", "intro") == [
        'Label Sequence 5 Cue 1 "intro"', 'Label Sequence 5 Cue 2 "intro"']


@pytest.mark.parametrize("field,value,cues", [
    ("fade", "abc", ["1"]), ("fade", "-1", ["1"]), ("trig", "bogus", ["1"]),
    ("mode", "x", ["1"]), ("snap", "150", ["1"]), ("nope", "1", ["1"]),
    ("fade", "1", []), ("fade", "1", ["1; Delete Sequence 1"]),
])
def test_edit_rejects(field, value, cues):
    with pytest.raises(ValueError):
        edit_commands(5, cues, field, value)


def test_label_command():
    assert label_command(9998, 'Intro "A"') == "Label Sequence 9998 \"Intro 'A'\""
    with pytest.raises(ValueError):
        label_command(9998, "  ")


def test_plan_edit_display_values():
    from seq.sequences import plan_edit
    assert plan_edit(5, ["1"], "outfade", "")[1] == ""
    assert plan_edit(5, ["1"], "delay", "")[1] == "0"
    assert plan_edit(5, ["1"], "fade", "2,50")[1] == "2.5"
    assert plan_edit(5, ["1"], "trig", "bpm")[1] == "BPM"
    assert plan_edit(5, ["1"], "cmd", "")[1] == ""
    assert plan_edit(5, ["1"], "name", 'a "b"')[1] == "a 'b'"


def test_check_missing_object():
    from seq.sequences import _check
    _check(["WARNING, NO OBJECTS FOUND FOR LIST"], "List")          # empty pool: fine
    with pytest.raises(RuntimeError):
        _check(["WARNING, NO OBJECTS FOUND FOR LABEL"], "Label", missing_is_error=True)


def test_delete_command():
    from seq.sequences import delete_command
    assert delete_command(9996, ["2", "3.5"], True) == "Delete Sequence 9996 Cue 2 + 3.5 /cueonly"
    assert delete_command(9996, ["2"], False) == "Delete Sequence 9996 Cue 2"
    with pytest.raises(ValueError):
        delete_command(9996, [], False)


class FakeControl:
    """Replays console answers for exchange() calls, records what was sent."""

    def __init__(self, answers):
        import threading
        self.lock = threading.Lock()
        self.answers = list(answers)
        self.sent = []

    def exchange(self, cmd, timeout=6.0, expect_echo=True, until=None):
        self.sent.append(cmd)
        return self.answers.pop(0)


@pytest.mark.parametrize("desc", [
    "Confirm Undo : Undo: Delete Sequ 9994 'probe',Cue 2 'pont' (0:00:02 ago) :",
    "Confirm Undo : Undo: Delete 2 Cue Objects (Sequ 9994 'test oops') (0:00:01 ago) :",
])
def test_undo_delete_confirms(desc):
    from seq.sequences import undo_delete
    fc = FakeControl([[desc], ["- Selected Ok", "Oopsed: Delete Sequ 9994"]])
    undo_delete(fc, 9994)
    assert fc.sent == ["Oops", "1"]


def test_undo_delete_refuses_other_action():
    from seq.sequences import undo_delete
    fc = FakeControl([["Confirm Undo : Undo: Clear All Values (0:00:09 ago) :"], ["Error #52"]])
    with pytest.raises(RuntimeError):
        undo_delete(fc, 9994)
    assert fc.sent == ["Oops", "2"]


def test_undo_delete_other_sequence_refused():
    from seq.sequences import undo_delete
    fc = FakeControl([["Confirm Undo : Undo: Delete Sequ 99941 'x',Cue 2 (0:00:02 ago) :"], ["Error #52"]])
    with pytest.raises(RuntimeError):
        undo_delete(fc, 9994)
    assert fc.sent == ["Oops", "2"]


@pytest.mark.parametrize("cmd,expect", [
    ("List Sequence 9998 Cue", None),
    ("Go Executor 1.1", None),
    ("Label Sequence 9998", {"seqs": [9998], "lists": True, "all": False, "pending": True}),
    ('Label Sequence 9998 "x"', {"seqs": [9998], "lists": True, "all": False, "pending": False}),
    ('Label Sequence 9998 Cue 2 "x"', {"seqs": [9998], "lists": False, "all": False, "pending": False}),
    ("Assign Sequence 5 Cue 1 /fade=2", {"seqs": [5], "lists": False, "all": False, "pending": False}),
    ("Assign Executor 1.180", {"seqs": [], "lists": True, "all": False, "pending": False}),
    ("Edit Executor 1.4", {"seqs": [6], "lists": False, "all": False, "pending": True}),
    ("Edit Executor 4", {"seqs": [6], "lists": False, "all": False, "pending": True}),
    ("Delete Sequence 9993 Thru 9994 /nc", {"seqs": [9993, 9994], "lists": True, "all": False, "pending": False}),
    ("Copy Sequence 9998 At 9994 /nc", {"seqs": [9994, 9998], "lists": True, "all": False, "pending": False}),
    ("Store Cue 3", {"seqs": [], "lists": False, "all": True, "pending": False}),
    ("Oops", {"seqs": [], "lists": True, "all": True, "pending": False}),
])
def test_classify_change(cmd, expect):
    from seq.sequences import classify_change
    assert classify_change(cmd, {"1.4": 6}) == expect


def test_macro_lines_and_commands():
    from pathlib import Path
    from seq import macros as mc
    raw = (Path(__file__).parent / "fixtures" / "macro_lines.txt").read_text(encoding="utf-8").splitlines()
    ls = mc.parse_lines(raw)
    assert [(x.line, x.cmd, x.wait, x.info, x.disabled) for x in ls] == [
        (1, "Label Group 1 'x'", "Follow", "", False),
        (2, "List", "0.50", "note", False),
        (3, "ClearAll", "Go", "", True)]
    assert mc.plan_edit(999, [2, 1], "cmd", 'Label Group 1 "x"') == (
        ["Assign Macro 1.999.1 /cmd=\"Label Group 1 'x'\"", "Assign Macro 1.999.2 /cmd=\"Label Group 1 'x'\""],
        "Label Group 1 'x'")
    assert mc.plan_edit(9, [1], "cmd", "")[0] == ['Assign Macro 1.9.1 /cmd=" "']
    assert mc.plan_edit(9, [1], "wait", "go") == (['Assign Macro 1.9.1 /wait="Go"'], "Go")
    assert mc.plan_edit(9, [1], "wait", "") == (['Assign Macro 1.9.1 /wait="Follow"'], "Follow")
    assert mc.plan_edit(9, [1], "wait", "0,5") == (["Assign Macro 1.9.1 /wait=0.5"], "0.5")
    assert mc.plan_edit(9, [1], "disabled", True) == (["Assign Macro 1.9.1 /disabled=yes"], True)
    assert mc.add_line_commands(9, 2, "Go Macro 3") == ["Store Macro 1.9.3", 'Assign Macro 1.9.3 /cmd="Go Macro 3"']
    assert mc.add_line_commands(9, 0, "") == ["Store Macro 1.9.1"]
    assert mc.delete_commands(9, [1, 3, 2]) == ["Delete Macro 1.9.3", "Delete Macro 1.9.2", "Delete Macro 1.9.1"]
    assert mc.label_command(9, "a\"b") == 'Label Macro 9 "a\'b"'
    import pytest
    for bad in (("wait", "x"), ("nope", "1")):
        with pytest.raises(ValueError):
            mc.plan_edit(9, [1], *bad)
