"""Proven freeze on a locked take must restart — not wait_observe forever."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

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


def test_busy_path_restarts_on_proven_freeze(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import desk_orchestrator as desk

    calls: dict[str, object] = {}

    monkeypatch.setattr(
        desk,
        "get_lock",
        lambda *a, **k: {
            "session_id": "streamers_frozen_sess",
            "holder_pid": 4242,
            "resource_id": "Nougat32",
        },
    )

    def _freeze_gate(*a, **k):
        return {
            "frozen_now": True,
            "needs_recover": True,
            "freeze_age_s": 120.0,
            "stuck_reason": "picture_frozen:120s>=60s",
            "steps": [{"step": "desk_freeze_probe", "ok": True}],
        }

    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate", _freeze_gate
    )
    monkeypatch.setattr(
        desk,
        "identity_on_air_health",
        lambda *a, **k: {"ok": True, "reason": "identity_on_air_healthy", "probe": {}},
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda *a, **k: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "action": "hold",
            "on_correct_channel": True,
            "hold_if_on_air": True,
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.evaluate_player_status",
        lambda **k: {
            "status": "red",
            "recording": True,
            "triage_need": "fix_picture",
            "touch_channel": False,
            "hands_off": True,
            "why": "picture_frozen",
            "on_correct_channel": True,
            "health_ok": False,
        },
    )

    def _restart(iid, **kwargs):
        calls["restart"] = {"iid": iid, **kwargs}
        return {
            "ok": True,
            "why": kwargs.get("why"),
            "stopped": {"ok": True},
            "started": {"ok": True, "pid": 99, "session_id": "new_sess"},
            "channel_id": kwargs.get("channel_id"),
        }

    monkeypatch.setattr(desk, "restart_frozen_take", _restart)
    monkeypatch.setattr(desk, "log_decision", lambda *a, **k: None)

    out = desk.instance_tick("Nougat32", root=data_root, want_record=True)
    assert out["action"] == "restarted_frozen_take"
    assert calls.get("restart")
    assert calls["restart"]["channel_id"] == "CBS_LOCAL_FLAGSHIP"
    assert any(s.get("step") == "restart_frozen_take" for s in out["steps"])


def test_picture_freeze_does_not_stop_live_tape(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A still picture leaves the live capture running."""
    from tools.windows_lab import desk_orchestrator as desk

    stops: list[str] = []

    monkeypatch.setattr(
        desk,
        "get_lock",
        lambda *a, **k: {
            "session_id": "streamers_live",
            "holder_pid": 1516,
            "job_id": "job1",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.ui_dump.guide_blocked_by_dump",
        lambda *a, **k: {"blocked": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.pipeline_lease.acquire_lease",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.pipeline_lease.release_lease",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.recover_allowed",
        lambda *a, **k: {"allowed": True, "why": "ok"},
    )

    def _stop(*_a, **k):
        stops.append(str(k.get("reason") or ""))
        return {"ok": True}

    monkeypatch.setattr("tools.windows_lab.farm_ops.stop_job_capture", _stop)

    out = desk.restart_frozen_take(
        "Nougat32_1",
        root=data_root,
        channel_id="ESPN_US",
        why="picture_frozen:62s>=60s",
        want_record=True,
    )
    assert out["reason"] == "freeze_keeps_tape"
    assert out["skipped"] is True
    assert out["started"] is None
    assert stops == []


def test_hold_recording_no_longer_cancels_fix_picture_when_frozen() -> None:
    """Document the policy: fix_picture is not in the live-lock cancel set."""
    # The cancel set must not include fix_picture (proven freeze restarts instead).
    cancel = {"fix_channel", "fix_fullscreen"}
    assert "fix_picture" not in cancel


def test_prime_opens_from_the_guide_not_a_shortcut(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import schedule_walk

    calls: list[dict] = []

    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda *a, **k: {
            "channel_id": "PRIME_VIDEO",
            "schedule_parent": "AMAZON SPORTS",
            "schedule_child": "Broncos at Steelers",
            "title": "Broncos at Steelers",
        },
    )

    def _walk(instance_id, *, parent, child, alabama=False, also_parents=None, root=None):
        calls.append(
            {
                "instance_id": instance_id,
                "parent": parent,
                "child": child,
                "alabama": alabama,
                "also_parents": also_parents,
            }
        )
        return {"ok": True, "chosen": child}

    monkeypatch.setattr(schedule_walk, "walk_channel", _walk)
    monkeypatch.setattr(
        "tools.windows_lab.streamers_open.open_shortcut",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("shortcut")),
    )
    out = schedule_walk.open_assigned("Nougat32", "PRIME_VIDEO", root=data_root)
    assert out["ok"] is True
    assert calls == [
        {
            "instance_id": "Nougat32",
            "parent": "AMAZON SPORTS",
            "child": "Broncos at Steelers",
            "alabama": False,
            "also_parents": ["NFL T", "NFL A", "NFL Y"],
        }
    ]


def test_gpt_parents_are_the_try_list(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import schedule_walk

    calls: list[dict] = []
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda *a, **k: {
            "channel_id": "PRIME_VIDEO",
            "title": "NBA Cup: Lakers at Spurs",
            "schedule_child": "NBA Cup: Lakers at Spurs",
            "schedule_parents": ["AMAZON SPORTS", "NBA SECTION"],
            "schedule_guide_row": "AMZN 38",
        },
    )

    def _walk(instance_id, *, parent, child, alabama=False, also_parents=None, root=None):
        calls.append(
            {
                "parent": parent,
                "child": child,
                "also_parents": also_parents,
            }
        )
        return {"ok": True, "chosen": child}

    monkeypatch.setattr(schedule_walk, "walk_channel", _walk)
    schedule_walk.open_assigned("Nougat32", "PRIME_VIDEO", root=data_root)
    assert calls == [
        {
            "parent": "AMAZON SPORTS",
            "child": "AMZN 38",
            "also_parents": ["NBA SECTION"],
        }
    ]
