"""Tape watchdog scoreboard: expected vs live under always-record."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.tape_watchdog import evaluate_tape_health

ET = ZoneInfo("America/New_York")


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    monkeypatch.setenv("OHUSH_RECORD_POLICY_PASSWORD", "test-secret")
    ensure_data_layout(root)
    # Minimal dual instances so expected_sessions can be >0
    from tools.windows_lab.instances import upsert_instance

    upsert_instance(
        "Nougat32",
        {"enabled": True, "source_kind": "streamers"},
        root=root,
    )
    upsert_instance(
        "Nougat32_1",
        {"enabled": True, "source_kind": "streamers"},
        root=root,
    )
    return root


def test_afternoon_expects_tape_gap(data_root: Path, monkeypatch: pytest.MonkeyPatch):
    afternoon = datetime(2026, 11, 23, 14, 0, tzinfo=ET)

    def _fake_policy(now=None, root=None):
        return {
            "must_record": True,
            "label_window": False,
            "want_record": True,
            "why": "always_record_outside_label_window",
            "exception": None,
        }

    def _fake_sched(now=None, root=None):
        return {"mode": "day_capture", "do_record": True}

    monkeypatch.setattr(
        "tools.windows_lab.record_policy.evaluate_record_policy", _fake_policy
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.schedule_window", _fake_sched
    )
    # Ignore real now inside evaluate — policy/sched already faked
    health = evaluate_tape_health(root=data_root, max_streams=2)
    assert health["want_record"] is True
    assert health["expected_sessions"] == 2
    assert health["live_sessions"] == 0
    assert health["gap"] == 2


def test_label_window_expects_zero(data_root: Path, monkeypatch: pytest.MonkeyPatch):
    def _fake_policy(now=None, root=None):
        return {
            "must_record": False,
            "label_window": True,
            "want_record": False,
            "why": "label",
            "exception": None,
        }

    def _fake_sched(now=None, root=None):
        return {"mode": "overnight_verdict", "do_record": False}

    monkeypatch.setattr(
        "tools.windows_lab.record_policy.evaluate_record_policy", _fake_policy
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.schedule_window", _fake_sched
    )
    health = evaluate_tape_health(root=data_root, max_streams=2)
    assert health["want_record"] is False
    assert health["expected_sessions"] == 0
    assert health["gap"] == 0


def test_emails_after_15_minutes_down(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import tape_watchdog as tw

    sent: list[dict] = []
    health = {
        "want_record": True,
        "gap": 2,
        "live_sessions": 0,
        "expected_sessions": 2,
        "schedule_unmet": 0,
        "instances": [],
        "utc": "t",
        "policy_why": "always_record",
        "schedule_mode": "day_capture",
    }
    monkeypatch.setattr(tw, "evaluate_tape_health", lambda **k: dict(health))
    monkeypatch.setattr(
        "tools.windows_lab.record_policy.evaluate_record_policy",
        lambda **k: {"must_record": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.schedule_window",
        lambda **k: {"mode": "day_capture", "do_record": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.is_paused",
        lambda *a, **k: {"active": False, "booth": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr("tools.windows_lab.farm_ops.emit", lambda *a, **k: None)

    def _notify(event, **k):
        sent.append({"event": event, **k})
        return {"ok": True}

    monkeypatch.setattr("tools.windows_lab.notify.notify", _notify)

    tw._save_state({"gap_streak": 13, "schedule_fail_streak": 0}, data_root)
    early = tw._ensure_tape_body(root=data_root, start_missing=False)
    assert early["gap_streak"] == 14
    assert sent == []

    tw._save_state({"gap_streak": 14, "schedule_fail_streak": 0}, data_root)
    late = tw._ensure_tape_body(root=data_root, start_missing=False)
    assert late["gap_streak"] == 15
    assert sent and sent[0]["event"] == "tape_gap"
    assert sent[0]["channels"] == "email"


def test_dark_player_records_without_the_right_channel(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import tape_watchdog as tw

    calls: list[dict] = []
    health = {
        "want_record": True,
        "gap": 1,
        "live_sessions": 1,
        "expected_sessions": 2,
        "schedule_unmet": 2,
        "instances": [
            {
                "instance_id": "Nougat32",
                "live": True,
                "channel_id": "PRIME_VIDEO",
                "schedule_unmet": True,
            },
            {
                "instance_id": "Nougat32_1",
                "live": False,
                "channel_id": "ABC_LOCAL_FLAGSHIP",
                "schedule_unmet": True,
            },
        ],
        "utc": "t",
        "policy_why": "always_record",
        "schedule_mode": "day_capture",
    }
    monkeypatch.setattr(tw, "evaluate_tape_health", lambda **k: dict(health))
    monkeypatch.setattr(
        "tools.windows_lab.record_policy.evaluate_record_policy",
        lambda **k: {"must_record": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.schedule_window",
        lambda **k: {"mode": "day_capture", "do_record": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.is_paused",
        lambda *a, **k: {"active": False, "booth": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr("tools.windows_lab.farm_ops.emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.notify.notify", lambda *a, **k: {"ok": True}
    )

    def _start(**k):
        calls.append(k)
        return {"ok": True, "session_id": "sess", "pid": 1}

    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record", _start
    )
    out = tw._ensure_tape_body(root=data_root, start_missing=True)
    assert calls and calls[0]["instance_id"] == "Nougat32_1"
    assert calls[0]["channel_id"] == "ON_AIR_CONTINUE"
    assert calls[0]["skip_off_air_gate"] is True
    assert len(calls) == 1
    assert any(
        s.get("instance_id") == "Nougat32" and s.get("why") == "already_recording"
        for s in out.get("skipped") or []
    )
