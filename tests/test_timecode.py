from pathlib import Path

import pytest

from seq.tc_console import LIST_RE
from seq.timecode import TcDoc, TcEvent, from_xml, normalize_command, to_frames, to_xml

# Real console export (Timecode 4 probe, onPC 3.9.60), trimmed.
EXPORT = """<?xml version="1.0" encoding="utf-8"?>
<MA xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns="http://schemas.malighting.de/grandma2/xml/MA" major_vers="3" minor_vers="9" stream_vers="60">
	<Timecode index="3" lenght="300" play_mode="Play">
		<Track index="0" active="true" expanded="true">
			<Object name="Pulse Rouge 1.1">
				<No>30</No><No>1</No><No>1</No><No>1</No>
			</Object>
			<SubTrack index="0">
				<Event index="0" command="Go" pressed="true" step="1" />
				<Event index="4" time="50" command="Go Back" pressed="true" step="2" />
				<Event index="6" time="70" command="Flash On" pressed="true" step="2" />
				<Event index="7" time="80" command="Bogus" pressed="true" step="2" />
			</SubTrack>
		</Track>
		<Track index="2" active="true" expanded="true">
			<Object name="TestA Chaser 1.20">
				<No>30</No><No>1</No><No>1</No><No>20</No>
			</Object>
			<SubTrack index="0">
				<Event index="0" time="10" command="Goto" pressed="true" step="3">
					<Cue name="Cue 3"><No>1</No><No>20</No><No>3</No></Cue>
				</Event>
			</SubTrack>
		</Track>
	</Timecode>
</MA>
"""


def test_parse_console_export():
    doc = from_xml(EXPORT, slot=4)
    assert doc.slot == 4
    assert doc.length == pytest.approx(10.0)
    a, b = doc.tracks
    assert (a.exec, a.name, a.sequence) == ("1.1", "Pulse Rouge", None)
    assert [(e.time, e.command) for e in a.events] == [
        (0.0, "Go"), (pytest.approx(50 / 30), "Go Back"), (pytest.approx(70 / 30), "Flash On")]
    assert (b.exec, b.sequence) == ("1.20", 20)
    assert b.events[0].command == "Goto" and b.events[0].cue == 3


def test_roundtrip_keeps_frames_targets_and_cues():
    doc = from_xml(EXPORT)
    again = from_xml(to_xml(doc))
    assert again.to_dict() == doc.to_dict()


def test_xml_uses_frames_and_omits_zero_time():
    doc = TcDoc.from_dict({"tracks": [{"exec": "1.20", "sequence": 20, "events": [
        {"time": 0, "command": "Go"}, {"time": 0.25, "command": "Goto", "cue": 2}]}]})
    xml = to_xml(doc)
    assert '<Event index="0" command="Go" pressed="true" />' in xml
    assert 'time="8"' in xml           # 0.25 s * 30 = 7.5 -> 8 frames
    assert "<No>30</No>" in xml and "<No>20</No>" in xml
    assert "\t\t\t\t\t\t<No>1</No>\n\t\t\t\t\t\t<No>20</No>\n\t\t\t\t\t\t<No>2</No>" in xml


def test_times_snap_to_frames():
    ev = TcEvent(time=1.01, command="Go")
    ev.validate()
    assert ev.time == pytest.approx(30 / 30) and to_frames(1.01) == 30


@pytest.mark.parametrize("raw, norm", [("go back", "Go Back"), ("GoBack", "Go Back"),
                                       ("flashon", "Flash On"), ("TOGGLE", "Toggle")])
def test_command_normalization(raw, norm):
    assert normalize_command(raw) == norm


def test_validation_errors():
    with pytest.raises(ValueError):
        TcDoc.from_dict({"tracks": [{"exec": "1.1", "events": [{"time": 1, "command": "Goto"}]}]})
    with pytest.raises(ValueError):  # cue without a known sequence
        TcDoc.from_dict({"tracks": [{"exec": "1.1", "events": [{"time": 1, "command": "Goto", "cue": 2}]}]})
    with pytest.raises(ValueError):
        TcDoc.from_dict({"tracks": [{"exec": "x", "events": []}]})
    with pytest.raises(ValueError):
        normalize_command("Release")


def test_length_grows_to_cover_events():
    doc = TcDoc.from_dict({"length": 5, "tracks": [{"exec": "1.1", "events": [{"time": 12, "command": "Go"}]}]})
    assert doc.length == pytest.approx(13)


def test_list_timecode_line():
    line = "Timecode 2 Mon intro  Intern  1:03    0:00    Endless Repeat"
    m = LIST_RE.match(line)
    assert m and m.group(1) == "2" and m.group(2) == "Mon intro"


FADER_EXPORT = """<?xml version="1.0" encoding="utf-8"?>
<MA xmlns="http://schemas.malighting.de/grandma2/xml/MA">
	<Timecode index="0" lenght="33" frame_format="30 FPS">
		<Track index="1" active="true" expanded="true" sort_order="1">
			<Object name="Pulse Blanc 1.4"><No>30</No><No>1</No><No>1</No><No>4</No></Object>
			<SubTrack index="0">
				<Event index="0" time="20" command="Go" pressed="true" step="1">
					<Cue name="Cue 1"><No>1</No><No>4</No><No>1</No></Cue>
				</Event>
			</SubTrack>
			<SubTrack index="1" fader_command="Master">
				<Event index="0" time="8" fader_level="0" />
				<Event index="1" time="20" fader_level="1" />
				<Event index="2" time="30" fader_level="0" />
			</SubTrack>
			<SubTrack index="2" fader_command="Speed">
				<Event index="0" time="3" command="&gt;&gt;&gt;" fader_level="0.25" />
			</SubTrack>
			<SubTrack index="3">
				<Event index="0" time="4" step="4294967295" fader_level="0.25" />
			</SubTrack>
		</Track>
	</Timecode>
</MA>
"""


def test_fader_subtracks_parsed():
    (t,) = from_xml(FADER_EXPORT).tracks
    assert [e.command for e in t.events] == ["Go"]
    assert [f.command for f in t.faders] == ["Master", "Speed"]
    master = t.faders[0]
    assert [(round(p.time * 30), p.level) for p in master.points] == [(8, 0), (20, 1), (30, 0)]


def test_fader_subtracks_written_and_roundtrip():
    doc = from_xml(FADER_EXPORT)
    xml = to_xml(doc)
    assert '<SubTrack index="1" fader_command="Master">' in xml
    assert '<Event index="1" time="20" fader_level="1" />' in xml
    assert "command" not in xml.split('fader_command="Speed"')[1].split("</SubTrack>")[0]
    assert from_xml(xml).to_dict() == doc.to_dict()


def test_fader_validation():
    with pytest.raises(ValueError):
        TcDoc.from_dict({"tracks": [{"exec": "1.1", "faders": [{"command": "X", "points": []}]}]})
    with pytest.raises(ValueError):
        TcDoc.from_dict({"tracks": [{"exec": "1.1", "faders": [{"command": "Master"}, {"command": "Master"}]}]})
    d = TcDoc.from_dict({"tracks": [{"exec": "1.1", "faders": [
        {"command": "Master", "points": [{"time": 2, "level": 1.7}, {"time": 1, "level": -1}]}]}]})
    pts = d.tracks[0].faders[0].points
    assert [(p.time, p.level) for p in pts] == [(1, 0), (2, 1)]


def test_audio_reference_is_kept_but_never_sent():
    from seq.timecode import safe_audio_name
    d = {"tracks": [{"exec": "1.1", "events": [{"time": 1, "command": "Go"}]}],
         "audio": {"name": "Mon morceau (v2).wav", "offset": 0.25, "sensitivity": 3,
                   "markers": [2.5, 0.5, 0.5, -1]}}
    doc = TcDoc.from_dict(d)
    assert doc.audio.markers == [0.5, 2.5] and doc.audio.sensitivity == 1.0
    assert TcDoc.from_dict(doc.to_dict()).to_dict() == doc.to_dict()
    xml = to_xml(doc)
    assert "morceau" not in xml and "audio" not in xml.lower()
    assert TcDoc.from_dict({"audio": None}).audio is None
    assert safe_audio_name(r"C:\Music\Été à Paris!.MP3") == "_t_ _ Paris_.MP3"
    for bad in ["../x.wav", "evil.exe", "", ".wav"]:
        if bad == "../x.wav":
            assert safe_audio_name(bad) == "x.wav"     # path is stripped, never followed
            continue
        with pytest.raises(ValueError):
            safe_audio_name(bad)
    with pytest.raises(ValueError):
        TcDoc.from_dict({"audio": {"name": "../../x.wav"}})


def test_server_static_page_exists():
    assert (Path(__file__).resolve().parent.parent / "web" / "timecode.html").exists()
