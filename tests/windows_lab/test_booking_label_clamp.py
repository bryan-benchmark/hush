"""Capture bookings must stop at the Lab label window (02:00–06:00 ET)."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.recording_schedule import (
    clamp_capture_booking_to_label_window,
    load_bookings,
    save_bookings,
    upsert_booking,
)

ET = ZoneInfo("America/New_York")


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_rest_of_night_cuts_at_2am():
    start = datetime(2026, 11, 22, 23, 22, tzinfo=ET)
    end = datetime(2026, 11, 23, 6, 0, tzinfo=ET)
    s, e, meta = clamp_capture_booking_to_label_window(start, end)
    assert s == start
    assert e == datetime(2026, 11, 23, 2, 0, tzinfo=ET)
    assert meta["clamped"] is True
    assert meta["reason"] == "end_past_label_start"


def test_start_inside_label_snaps_to_6am():
    start = datetime(2026, 11, 23, 3, 0, tzinfo=ET)
    end = datetime(2026, 11, 23, 8, 0, tzinfo=ET)
    s, e, meta = clamp_capture_booking_to_label_window(start, end)
    assert s == datetime(2026, 11, 23, 6, 0, tzinfo=ET)
    assert e == end  # still before next night's 02:00
    assert meta["clamped"] is True
    assert meta["reason"] == "start_inside_label_window"


def test_skip_may_cover_label_window():
    start = datetime(2026, 11, 22, 23, 0, tzinfo=ET)
    end = datetime(2026, 11, 23, 6, 0, tzinfo=ET)
    s, e, meta = clamp_capture_booking_to_label_window(start, end, skip=True)
    assert s == start and e == end
    assert meta["clamped"] is False


def test_upsert_clamps_overnight_news(data_root: Path):
    out = upsert_booking(
        {
            "id": "news_through_label",
            "start_et": "2026-11-22T23:22:00-05:00",
            "end_et": "2026-11-23T06:00:00-05:00",
            "stream_a": "ABC_NEWS_LIVE",
            "stream_b": "BBC_NEWS",
            "why": "rest of the night",
            "set_by": "test",
        },
        root=data_root,
    )
    assert out["ok"] is True
    assert out["clamp"]["clamped"] is True
    end = datetime.fromisoformat(out["booking"]["end_et"])
    assert end.hour == 2 and end.minute == 0


def test_normalize_clamps_through_6am(data_root: Path):
    from tools.windows_lab.recording_schedule import normalize_bookings

    rows = normalize_bookings(
        [
            {
                "id": "stale",
                "start_et": "2026-11-22T23:22:00-05:00",
                "end_et": "2026-11-23T06:00:00-05:00",
                "stream_a": "ABC_NEWS_LIVE",
                "stream_b": "BBC_NEWS",
                "skip": False,
                "why": "stale through label",
                "set_by": "test",
                "set_utc": "2026-11-23T04:26:09+00:00",
            }
        ]
    )
    assert rows
    end = datetime.fromisoformat(str(rows[0]["end_et"]))
    assert end.astimezone(ET).hour == 2
    _ = data_root
