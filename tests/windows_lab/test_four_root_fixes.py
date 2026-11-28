"""Four thrash roots: honest identity, filler hold, guide dump gate, one starter."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_session_id_token_match_not_stamp_alone() -> None:
    from tools.windows_lab.recording_schedule import (
        _on_correct_channel,
        session_id_matches_channel,
    )

    assert session_id_matches_channel(
        "streamers_CNN_US_Nougat32_20260101", "CNN_US"
    )
    assert not session_id_matches_channel(
        "streamers_ON_AIR_CONTINUE_Nougat32_20260101", "CNN_US"
    )
    # Stamp CNN on filler session must not read correct.
    assert not _on_correct_channel(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "intended_hold_channel_id": "CNN_US",
            "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US", "hold_if_on_air": True},
        session_id="streamers_ON_AIR_CONTINUE_Nougat32_x",
    )
    assert _on_correct_channel(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "selected_title": "US: CNN",
            "session_id": "streamers_CNN_US_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US", "hold_if_on_air": True},
        session_id="streamers_CNN_US_Nougat32_x",
    )
    # Session label + stamp without glass chrome still false.
    assert not _on_correct_channel(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "session_id": "streamers_CNN_US_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US", "hold_if_on_air": True},
        session_id="streamers_CNN_US_Nougat32_x",
    )


def test_filler_covering_named_holds() -> None:
    from tools.windows_lab.recording_schedule import board_channel_decision

    row = board_channel_decision(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "intended_hold_channel_id": "CNN_US",
            "selected_title": "WVTM 13",
            "local_network": "NBC",
            "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        dump_blocked=True,
        session_id="streamers_ON_AIR_CONTINUE_Nougat32_x",
    )
    assert row["on_correct_channel"] is False
    assert row["action"] == "hold"
    assert row["touch_channel"] is False
    assert row["why"] == "filler_covering_named"

    # Dump healthy + wrong glass on filler → retune toward schedule.
    go = board_channel_decision(
        {
            "ui_kind": "player_fullscreen",
            "selected_title": "WVTM 13",
            "local_network": "NBC",
            "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        dump_blocked=False,
        session_id="streamers_ON_AIR_CONTINUE_Nougat32_x",
    )
    assert go["on_correct_channel"] is False
    assert go["action"] == "retune"
    assert go["touch_channel"] is True


def test_named_session_on_correct_holds() -> None:
    from tools.windows_lab.recording_schedule import board_channel_decision

    row = board_channel_decision(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "selected_title": "US: CNN",
            "session_id": "streamers_CNN_US_Nougat32_x",
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        session_id="streamers_CNN_US_Nougat32_x",
    )
    assert row["on_correct_channel"] is True
    assert row["action"] == "hold"


def test_stamp_refuses_on_air_filler(monkeypatch: pytest.MonkeyPatch, data_root: Path) -> None:
    from tools.windows_lab import seat_agent

    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {
            "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
            "holder_pid": 1,
        },
    )
    cut_calls: list[str] = []

    def fake_cutover(iid, want, *, root, steps):
        cut_calls.append(want)
        steps.append({"step": "cutover_named_tape", "ok": True, "channel_id": want})
        return {"ok": True, "channel_id": want, "session_id": f"streamers_{want}_x"}

    monkeypatch.setattr(seat_agent, "_cutover_named_tape", fake_cutover)
    stamped: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.heartbeat_fix.stamp_verified_channel",
        lambda *a, **k: stamped.append(str(k.get("session_id") or a[1])),
    )
    steps: list[dict] = []
    out = seat_agent._stamp_cutover("Nougat32", "CNN_US", root=data_root, steps=steps)
    assert out.get("refused_filler_stamp") is True
    # Wrong glass → no named cutover (would invent a CNN session label).
    assert cut_calls == []
    assert stamped == []
    assert any(s.get("step") == "stamp_refused_filler" for s in steps)
    assert out.get("error") == "wrong_glass_no_named_cutover"


def test_claim_session_start_blocks_second(
    monkeypatch: pytest.MonkeyPatch, data_root: Path
) -> None:
    from tools.windows_lab import capture_hygiene

    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        capture_hygiene,
        "list_session_start_procs",
        lambda: [{"pid": 42, "instance_id": "Nougat32"}],
    )
    claim = capture_hygiene.claim_session_start("Nougat32", root=data_root)
    assert claim["ok"] is False
    assert claim["error"] == "session_start_already_running"

    monkeypatch.setattr(capture_hygiene, "list_session_start_procs", lambda: [])
    ok = capture_hygiene.claim_session_start("Nougat32", root=data_root)
    assert ok["ok"] is True


def test_claim_blocks_when_capturing(
    monkeypatch: pytest.MonkeyPatch, data_root: Path
) -> None:
    from tools.windows_lab import capture_hygiene

    lock = {
        "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
        "holder_pid": 9,
    }
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: lock,
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.lock_audio_still_capturing",
        lambda *a, **k: {"capturing": True},
    )
    monkeypatch.setattr(capture_hygiene, "list_session_start_procs", lambda: [])
    claim = capture_hygiene.claim_session_start("Nougat32", root=data_root)
    assert claim["ok"] is False
    assert claim["error"] == "already_capturing"


def test_open_paths_skip_when_dump_blocked(
    monkeypatch: pytest.MonkeyPatch, data_root: Path
) -> None:
    from tools.windows_lab.ui_dump import _set_inst_row
    from tools.windows_lab import streamers_open, us_locals

    _set_inst_row(
        data_root,
        "Nougat32",
        {"streak": 5, "circuit": "open", "last_reason": "empty_hierarchy"},
    )
    local = us_locals.open_local("ABC", instance_id="Nougat32", root=data_root)
    assert local.get("skipped") is True
    assert local.get("error") == "guide_blocked_by_dump"

    search = streamers_open.search_open(
        query="CNN", instance_id="Nougat32", root=data_root
    )
    assert search.get("skipped") is True
    assert search.get("error") == "guide_blocked_by_dump"

    shortcut = streamers_open.open_shortcut(
        "CNN_US", instance_id="Nougat32", root=data_root
    )
    assert shortcut.get("skipped") is True
    assert shortcut.get("error") == "guide_blocked_by_dump"


def test_record_off_suppressed_when_filler_live(
    monkeypatch: pytest.MonkeyPatch, data_root: Path
) -> None:
    from tools.windows_lab import live_capture_guards as lcg

    monkeypatch.setattr(
        "tools.windows_lab.farm_resources.memory_snapshot",
        lambda: {"ok": True, "avail_gb": 32.0},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record",
        lambda **k: {"ok": False, "error": "resource busy"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.off_air_gate.probe_instance_off_air",
        lambda *a, **k: {"off_air": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {
            "session_id": "streamers_ON_AIR_CONTINUE_Nougat32_x",
            "holder_pid": 1,
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.lock_audio_still_capturing",
        lambda *a, **k: {"capturing": True},
    )
    notified: list[str] = []
    monkeypatch.setattr(
        lcg,
        "_notify",
        lambda event, **k: notified.append(event) or {"ok": True, "event": event},
    )
    monkeypatch.setattr(lcg, "_emit", lambda *a, **k: None)
    out = lcg.start_on_air_after_terminal_fail(
        {"job_id": "j1", "instance_id": "Nougat32", "channel_id": "CNN_US", "label": "CNN"},
        root=data_root,
        minutes=30,
    )
    assert out["notify"].get("skipped") is True
    assert out["notify"].get("reason") == "filler_audio_live"
    assert notified == []


def test_notify_record_off_filler_is_false_positive() -> None:
    from tools.windows_lab.notify import _is_false_positive_alert

    assert _is_false_positive_alert(
        "record_off_live_sports",
        detail="CNN terminal open fail filler_audio_live on Nougat32",
    )
    assert _is_false_positive_alert(
        "record_off_live_sports",
        detail="ON_AIR_CONTINUE covering named window",
    )
