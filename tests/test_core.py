import time

import pytest

from seq.executors import parse_list
from seq.model import Pattern, StepTarget
from seq.scheduler import Scheduler, step_duration
from seq.telnet import PROMPT, LineSplitter, strip_iac


# ---------------------------------------------------------------- telnet parsing
def test_strip_iac_removes_negotiation():
    assert strip_iac(b"\xff\xfb\x01hello\xff\xf1!") == b"hello!"


def test_splitter_cleans_ansi_and_detects_prompts():
    sp = LineSplitter()
    raw = (
        b"Executing : \x1b[32mList\x1b[37m Executor 1.1\n\r"
        b"Exec 1.1  No.=1.1 Name=Pulse Sequence=Seq 1(3)\n\r"
        b"\r [Fixture]>\x1b[K"
    )
    assert sp.feed(raw) == ["Executing : List Executor 1.1", "Exec 1.1  No.=1.1 Name=Pulse Sequence=Seq 1(3)", PROMPT]


def test_splitter_prompt_glued_to_next_echo_and_split_chunks():
    sp = LineSplitter()
    out = sp.feed(b"Executing : ClearAll\n\r\r [Fixture]>Executing : Go Exec")
    out += sp.feed(b"utor 1.2\n\r")
    assert out == ["Executing : ClearAll", PROMPT, "Executing : Go Executor 1.2"]


# ---------------------------------------------------------------- executors
def test_parse_executor_list():
    lines = [
        "Exec 1.12  No.=1.12 Name=SEQ Track 2 Sequence=Seq 102(17) Width=1 SwopProtect=off",
        "Exec 1.2  No.=1.2 Name=Pulse Vert Sequence=Seq 2(3) Width=1",
        "Exec 1.20  No.=1.20 Name=Thing Sequence=None Width=1",
        "Seq 101 Cue 1 Part 0 : Go Executor 1.1",
    ]
    ex = parse_list(lines)
    assert [(e.exec, e.name, e.sequence) for e in ex] == [
        ("1.2", "Pulse Vert", 2),
        ("1.12", "SEQ Track 2", 102),
        ("1.20", "Thing", None),
    ]


# ---------------------------------------------------------------- model
@pytest.mark.parametrize(
    "action,cue,expected",
    [
        ("go", None, "Go Executor 1.2"),
        ("goback", None, "GoBack Executor 1.2"),
        ("goto", 3, "Goto Executor 1.2 Cue 3"),
        ("goto", 2.5, "Goto Executor 1.2 Cue 2.5"),
        ("toggle", None, "Toggle Executor 1.2"),
        ("top", None, "Top Executor 1.2"),
    ],
)
def test_target_commands(action, cue, expected):
    assert StepTarget("1.2", action, cue).command() == expected


def test_target_validation():
    with pytest.raises(ValueError):
        StepTarget.from_dict({"exec": "1.2; Blackout", "action": "go"})
    with pytest.raises(ValueError):
        StepTarget.from_dict({"exec": "1.2", "action": "goto"})


def test_activation_uses_default_target_and_mute_solo():
    p = Pattern(3)
    with pytest.raises(ValueError):
        p.set_step(1, 1, True)  # no target yet
    p.set_track(1, default_target={"exec": "1.1", "action": "go"})
    p.set_track(2, default_target={"exec": "1.2", "action": "go"})
    p.set_step(1, 1, True)
    p.set_step(2, 1, True)
    p.set_step(3, 1, True, StepTarget("1.3", "toggle"))
    assert p.commands_for(1) == ["Go Executor 1.1", "Go Executor 1.2", "Toggle Executor 1.3"]
    assert p.commands_for(2) == []
    p.set_track(2, muted=True)
    assert p.commands_for(1) == ["Go Executor 1.1", "Toggle Executor 1.3"]
    p.set_track(3, soloed=True)
    assert p.commands_for(1) == ["Toggle Executor 1.3"]
    # deactivating keeps the target for later re-activation
    p.set_step(3, 1, False)
    assert p.tracks[2].steps[0].target.exec == "1.3"


def test_paint_is_all_or_nothing_and_roundtrip():
    p = Pattern(2)
    with pytest.raises(ValueError):
        p.paint(1, [1, 2, 3], True)
    assert not any(s.active for s in p.tracks[0].steps)
    p.set_track(1, default_target={"exec": "1.5", "action": "go"}, name="Kick")
    p.paint(1, [1, 5, 9, 13], True)
    q = Pattern(2)
    q.load(p.to_dict())
    assert q.commands_for(5) == ["Go Executor 1.5"]
    assert q.tracks[0].name == "Kick"


# ---------------------------------------------------------------- scheduler
def test_step_durations_sum_to_one_bar():
    for bpm in (90, 122, 123, 174):
        for swing in (0.5, 0.6, 0.66, 0.75):
            bar = sum(step_duration(s, bpm, swing) for s in range(1, 17))
            assert bar == pytest.approx(4 * 60 / bpm)
    assert step_duration(1, 120, 0.6) == pytest.approx(0.15)
    assert step_duration(2, 120, 0.6) == pytest.approx(0.10)


def test_scheduler_keeps_absolute_grid():
    fired: list[tuple[int, float]] = []
    sch = Scheduler(fire=lambda s: fired.append((s, time.perf_counter())))
    sch.set_bpm(300)          # 16th = 50 ms
    sch.set_swing(0.6)        # 60 / 40 ms
    sch.start()
    sch.play(delay=0.02)
    time.sleep(1.25)
    sch.quit()
    sch.join(1)
    steps = [s for s, _ in fired]
    assert steps[:18] == list(range(1, 17)) + [1, 2]
    # compare each fire time to the ideal grid from the first fire
    t0 = fired[0][1]
    ideal = 0.0
    errs = []
    for i, (s, t) in enumerate(fired):
        errs.append(abs((t - t0) - ideal))
        ideal += step_duration(s, 300, 0.6)
    assert max(errs) < 0.004, f"max grid error {max(errs) * 1000:.2f} ms"
    assert sch.skipped == 0


def test_scheduler_resync_restarts_at_step_one():
    fired: list[int] = []
    sch = Scheduler(fire=fired.append)
    sch.set_bpm(300)
    sch.start()
    sch.play()
    time.sleep(0.32)
    sch.resync()
    time.sleep(0.12)
    sch.quit()
    sch.join(1)
    i = max(k for k, s in enumerate(fired) if s == 1)
    assert fired[i - 1] != 16 or i == 0  # step 1 came from the resync, not the bar wrap
    assert fired[i:i + 2] == [1, 2][: len(fired[i:i + 2])]


def test_control_session_unechoed_error():
    """A rejected command answers "Error #72" without its "Executing :" echo."""
    import threading
    from seq.telnet import ControlSession
    cs = ControlSession("127.0.0.1", 1, "u", "p", "t")
    cs.send = lambda *c: True
    cs._connected.set()
    out = {}
    th = threading.Thread(target=lambda: out.update(lines=cs.request("Assign Sequence 1 Cue 7 /fade=1", 2.0)))
    th.start()
    import time
    time.sleep(0.05)
    cs._dispatch("Error #72: COMMAND NOT EXECUTED")
    th.join(3)
    assert out["lines"] == ["Error #72: COMMAND NOT EXECUTED"]


def test_reset_to_default_brush():
    from seq.model import Pattern, StepTarget
    p = Pattern(1)
    p.set_track(1, default_target={"exec": "1.1", "action": "go"})
    p.set_step(1, 1, True)
    p.set_step(1, 2, True, StepTarget(exec="1.5", action="goto", cue=3.0))
    p.set_step(1, 3, False, StepTarget(exec="1.6", action="off"))
    p.reset_to_default(1, [1, 2, 3, 4])
    st = p.tracks[0].steps
    assert (st[1].active, st[1].target) == (True, StepTarget(exec="1.1", action="go"))
    assert (st[2].active, st[2].target) == (False, None)
    assert st[3].active is False
    # changing the default later does not move the reset step (it holds a copy)
    p.set_track(1, default_target={"exec": "1.2", "action": "go"})
    assert st[1].target.exec == "1.1"
    p2 = Pattern(1)
    p2.set_step(1, 2, False, StepTarget(exec="1.5"))
    p2.reset_to_default(1, [2])          # no default needed when nothing is active
    assert p2.tracks[0].steps[1].target is None


def test_flash_temp_held_until_track_moves_on():
    from seq.model import Pattern, StepTarget, release_command
    assert StepTarget(exec="1.4", action="flash").command() == "Flash Executor 1.4"
    assert StepTarget(exec="1.4", action="temp").command() == "Temp Executor 1.4"
    assert release_command("Temp Executor 1.4") == "Temp Off Executor 1.4"
    p = Pattern(2)
    fl = StepTarget(exec="1.4", action="flash")
    p.set_step(1, 1, True, fl)
    p.set_step(1, 2, True, fl)
    p.set_step(2, 1, True, StepTarget(exec="1.5", action="temp"))
    p.set_step(2, 2, True, StepTarget(exec="1.6", action="go"))
    assert p.holds_for(1) == {"Flash Executor 1.4", "Temp Executor 1.5"}
    assert p.holds_for(2) == {"Flash Executor 1.4"}
    assert p.holds_for(3) == set()
    p.set_track(1, muted=True)
    assert p.holds_for(1) == {"Temp Executor 1.5"}


def test_fire_presses_once_and_releases():
    from seq.server import App
    from seq.model import StepTarget
    sent = []
    app = App.__new__(App)
    from seq.model import Pattern
    app.pattern = Pattern(1)
    app._held = set()
    app.play = type("P", (), {"send_step": lambda self, c: sent.append(list(c))})()
    fl = StepTarget(exec="1.4", action="flash")
    app.pattern.set_step(1, 1, True, fl)
    app.pattern.set_step(1, 2, True, fl)
    app.pattern.set_step(1, 4, True, fl)
    for st in (1, 2, 3, 4):
        app._fire(st)
    app._release_all()
    assert sent == [["Flash Executor 1.4"], ["Flash Off Executor 1.4"],
                    ["Flash Executor 1.4"], ["Flash Off Executor 1.4"]]
