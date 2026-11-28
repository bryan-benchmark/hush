"""Booth TTL + overnight live-sports preempt guards."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.windows_lab import capture_pause
from tools.windows_lab.farm_loop import job_looks_live_sports, schedule_window

ET = ZoneInfo("America/New_York")


def test_booth_expires_after_until(tmp_path: Path, monkeypatch):
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    flag = root / "indexes" / "capture_pause.json"
    handoff = root / "indexes" / "HANDOFF.md"
    monkeypatch.setattr(capture_pause, "flag_path", lambda root=None: flag)
    monkeypatch.setattr(capture_pause, "handoff_board_path", lambda root=None: handoff)
    monkeypatch.setattr(capture_pause, "ensure_data_layout", lambda root=None: root)

    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    flag.write_text(
        json.dumps(
            {
                "active": True,
                "booth": True,
                "owner": "agent",
                "why": "test",
                "set_utc": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                "until_utc": past,
            }
        ),
        encoding="utf-8",
    )
    cleared = capture_pause.reclaim_expired_pause(root)
    assert cleared and cleared.get("expired")
    st = capture_pause.is_paused(root)
    assert not st.get("active")


def test_booth_on_writes_until(tmp_path: Path, monkeypatch):
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    flag = root / "indexes" / "capture_pause.json"
    handoff = root / "indexes" / "HANDOFF.md"
    monkeypatch.setattr(capture_pause, "flag_path", lambda root=None: flag)
    monkeypatch.setattr(capture_pause, "handoff_board_path", lambda root=None: handoff)
    monkeypatch.setattr(capture_pause, "ensure_data_layout", lambda root=None: root)

    out = capture_pause.set_paused(True, booth=True, why="ttl test", ttl_minutes=30, root=root)
    assert out.get("until_utc")
    assert out.get("ttl_minutes") == 30
    assert flag.is_file()


def test_job_looks_live_sports():
    assert job_looks_live_sports({"channel_id": "NBA_ESPN", "label": "Lakers"})
    assert job_looks_live_sports({"slot": "live_event", "channel_id": "X"})
    assert not job_looks_live_sports({"channel_id": "ABC_LOCAL_FLAGSHIP", "label": "morning"})


def test_overnight_live_preempt_when_pressure(monkeypatch):
    # 10:00 ET is inside overnight label window (02–16). Inject live pressure.
    local = datetime(2026, 11, 18, 10, 0, tzinfo=ET)
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.live_sports_pressure",
        lambda *a, **k: {"active": True, "why": "test:nba", "due_sports_jobs": []},
    )
    sched = schedule_window(local)
    assert sched["mode"] == "overnight_verdict_live_preempt"
    assert sched["do_record"] is True
    assert sched["do_label"] is True


def test_overnight_quiet_morning_no_sports(monkeypatch):
    local = datetime(2026, 11, 18, 10, 0, tzinfo=ET)  # Wed 10am ET — overnight, no NBA window

    def _no_jobs(root=None, status=None):
        return []

    monkeypatch.setattr("tools.windows_lab.scheduler.list_jobs", _no_jobs)
    sched = schedule_window(local)
    assert sched["mode"] == "overnight_verdict"
    assert sched["do_record"] is False


def test_evening_is_day_capture_with_nba_window(monkeypatch):
    # Primetime is outside overnight; record already on — booth TTL is the main rail.
    local = datetime(2026, 11, 18, 20, 0, tzinfo=ET)
    monkeypatch.setattr("tools.windows_lab.scheduler.list_jobs", lambda *a, **k: [])
    sched = schedule_window(local)
    assert sched["mode"] == "day_capture"
    assert sched["do_record"] is True
    assert sched.get("live_sports", {}).get("active") is True
