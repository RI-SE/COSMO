from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from cosmo.app.convert_app import ConvertConfig, _resolve_flight_record_sequence
from cosmo.cli.convert import int_or_auto
from cosmo.converters.openlabel_to_omega import openlabel_frame_span
from cosmo.corrections import select_flight_record_sequence


def _segment(start: str, end: str, height: float = 120.0) -> dict:
    return {"time_range": {"start": start, "end": end},
            "stats": {"osd": {"height_agl": {"mean": height}}}}


# A short take-off clip before the real recording, as in BorasEkas 2026-02-06 s1
TWO_SEGMENTS = {"sequences": [
    _segment("2026-02-06T09:00:00.000Z", "2026-02-06T09:00:40.000Z", height=82.0),
    _segment("2026-02-06T09:02:00.000Z", "2026-02-06T09:09:38.000Z"),
]}


def _write(tmp_path: Path, data: dict) -> str:
    path = tmp_path / "FlightRecord_x.video_stats.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_single_segment_is_used_without_video_length(tmp_path):
    path = _write(tmp_path, {"sequences": TWO_SEGMENTS["sequences"][:1]})
    assert select_flight_record_sequence(path, None)[0] == 0


def test_segment_matching_video_length_is_chosen(tmp_path):
    index, msg = select_flight_record_sequence(_write(tmp_path, TWO_SEGMENTS), 457.0)
    assert index == 1
    assert not msg.startswith("Warning")


def test_closest_segment_with_warning_when_nothing_matches(tmp_path):
    index, msg = select_flight_record_sequence(_write(tmp_path, TWO_SEGMENTS), 900.0)
    assert index == 1
    assert msg.startswith("Warning")


def test_unknown_video_length_falls_back_to_segment_0(tmp_path):
    index, msg = select_flight_record_sequence(_write(tmp_path, TWO_SEGMENTS), None)
    assert index == 0
    assert "unknown" in msg


def test_openlabel_frame_span_uses_highest_frame_index():
    ol = {"openlabel": {"frames": {"0": {}, "5": {}, "1199": {}}}}
    assert openlabel_frame_span(ol) == 1200
    assert openlabel_frame_span({"openlabel": {}}) == 0


def test_convert_resolves_auto_from_openlabel_length(tmp_path):
    openlabel = tmp_path / "an.json"
    openlabel.write_text(json.dumps({"openlabel": {"frames": {str(i): {} for i in range(0, 13740, 60)}}}),
                         encoding="utf-8")
    cfg = ConvertConfig(openlabel=str(openlabel), flight_record=_write(tmp_path, TWO_SEGMENTS), fps=30.0)
    messages = []
    resolved = _resolve_flight_record_sequence(cfg, openlabel, messages.append)
    assert resolved.flight_record_sequence == 1
    assert "segment 1 of 2" in messages[0]


def test_explicit_segment_is_kept(tmp_path):
    cfg = ConvertConfig(openlabel="unused.json", flight_record=_write(tmp_path, TWO_SEGMENTS),
                        flight_record_sequence=0)
    assert _resolve_flight_record_sequence(cfg, Path("unused.json"), None).flight_record_sequence == 0


def test_int_or_auto():
    assert int_or_auto("auto") is None
    assert int_or_auto("2") == 2
    with pytest.raises(argparse.ArgumentTypeError):
        int_or_auto("x")
