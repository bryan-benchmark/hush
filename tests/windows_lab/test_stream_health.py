"""Full-live = audio + picture (channel optional)."""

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


def test_audio_without_picture_not_live(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "sess1"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.lock_audio_still_capturing",
        lambda *a, **k: {"capturing": True, "why": "audio_live:ok"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.instance_freeze_stuck",
        lambda *a, **k: {
            "stuck": True,
            "freeze_age_s": 120,
            "stuck_reason": "picture_frozen:120s>=60s",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.assignment_for_tick",
        lambda *a, **k: {"channel_id": "CBS_LOCAL_FLAGSHIP", "on_correct_channel": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.stream_status.probe_instance_identity",
        lambda *a, **k: {"identity": {}, "ui_kind": "player"},
    )
    from tools.windows_lab.stream_health import full_live_status

    st = full_live_status("Nougat32", root=data_root)
    assert st["live"] is False
    assert st["audio_ok"] is True
    assert st["picture_ok"] is False
    assert "picture_frozen" in st["why"]


def test_wrong_channel_tape_live_schedule_unmet(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "sess1"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.lock_audio_still_capturing",
        lambda *a, **k: {"capturing": True, "why": "audio_live:ok"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.instance_freeze_stuck",
        lambda *a, **k: {"stuck": False, "sick": False, "freeze_age_s": 0},
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.assignment_for_tick",
        lambda *a, **k: {
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "on_correct_channel": False,
            "action": "open",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.stream_status.probe_instance_identity",
        lambda *a, **k: {"identity": {}, "ui_kind": "player"},
    )
    from tools.windows_lab.stream_health import full_live_status

    st = full_live_status("Nougat32", root=data_root)
    assert st["live"] is True
    assert st["tape_live"] is True
    assert st["schedule_unmet"] is True
    assert st["channel_ok"] is False
    assert "schedule_unmet" in st["why"] or "tape_ok_schedule_unmet" in st["why"]
    # Legacy fold still available for callers that ask for it.
    st2 = full_live_status(
        "Nougat32", root=data_root, require_correct_channel=True
    )
    assert st2["live"] is False
    assert "wrong_channel" in st2["why"]


def test_named_board_unproven_tape_ok(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "sess1"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.lock_audio_still_capturing",
        lambda *a, **k: {"capturing": True, "why": "audio_live:ok"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.instance_freeze_stuck",
        lambda *a, **k: {"stuck": False, "sick": False, "freeze_age_s": 0},
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.assignment_for_tick",
        lambda *a, **k: {
            "channel_id": "ESPN_US",
            "on_correct_channel": None,
            "action": "hold",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.stream_status.probe_instance_identity",
        lambda *a, **k: {"identity": {}, "ui_kind": None},
    )
    from tools.windows_lab.stream_health import full_live_status

    st = full_live_status("Nougat32_1", root=data_root)
    assert st["live"] is True
    assert st["tape_live"] is True
    assert st["schedule_unmet"] is True
    assert st["channel_ok"] is False
    assert st["schedule_ok"] is False
    assert "channel_unproven" in st["why"] or "tape_ok_channel_unproven" in st["why"]
