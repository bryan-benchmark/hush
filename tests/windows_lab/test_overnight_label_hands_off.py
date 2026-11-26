"""Overnight 02–06 ET: desk must not kill the labeler or boot HD-Players."""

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


def test_overnight_skips_dual_fleet_that_force_releases_label_lock(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import desk_orchestrator as desk

    calls: list[dict] = []

    def boom_dual(**kwargs):
        calls.append(kwargs)
        raise AssertionError("ensure_dual_fleet must not run in overnight label window")

    monkeypatch.setattr(
        desk,
        "schedule_window",
        lambda: {
            "mode": "overnight_verdict",
            "do_record": False,
            "do_label": True,
            "why": "label_window",
        },
    )
    monkeypatch.setattr(
        desk,
        "acquire_desk_lock",
        lambda root=None: (True, {"pid": 1}),
    )
    monkeypatch.setattr(desk, "release_desk_lock", lambda root=None: None)
    monkeypatch.setattr(desk, "heartbeat_desk_lock", lambda root=None: None)
    monkeypatch.setattr(
        desk,
        "preflight",
        lambda root=None, hold_lock=False: {
            "ok": True,
            "blockers": [],
            "warnings": [],
            "memory": {
                "avail_gb": 20.0,
                "allow_second_instance": True,
                "allow_record": False,
            },
            "allow_record": False,
            "allow_recover": False,
            "allow_vision": True,
            "allow_survival": True,
            "hd_players": 0,
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.record_policy.evaluate_record_policy",
        lambda root=None: {
            "must_record": False,
            "label_window": True,
            "exception": False,
            "why": "label_window",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.is_paused",
        lambda root=None: {"active": False, "booth": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.multi_instance.ensure_dual_fleet", boom_dual
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_ops.release_for_overnight_label",
        lambda *a, **k: {
            "ok": True,
            "skipped": True,
            "reason": "already_clear",
            "stopped_jobs": [],
            "stopped_instances": [],
            "released_locks": [],
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_label_lock.status",
        lambda root=None: {"held": False, "alive": False, "stale": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.spawn_verdict_worker",
        lambda root, overnight=True, pause_active=False: {
            "ok": True,
            "pid": 99,
            "detail": "test",
        },
    )
    monkeypatch.setattr(
        desk,
        "spawn_verdict_worker",
        lambda root, overnight=True, pause_active=False: {
            "ok": True,
            "pid": 99,
            "detail": "test",
        },
    )
    monkeypatch.setattr(desk, "enabled_streamers", lambda root=None: [])
    monkeypatch.setattr(desk, "_write_board", lambda *a, **k: data_root / "indexes" / "DESK.md")
    monkeypatch.setattr(desk, "_append", lambda *a, **k: None)
    monkeypatch.setattr(desk, "_DeskHeartbeat", lambda *a, **k: type("H", (), {"start": lambda self: None, "stop": lambda self: None})())

    out = desk.tick(root=data_root, max_streams=2, run_schedule=False)
    dual = [s for s in out.get("steps") or [] if s.get("step") == "ensure_dual_fleet"]
    assert dual, out.get("steps")
    assert dual[0].get("skipped") is True
    assert dual[0].get("reason") == "overnight_label_window"
    assert calls == []
    seat = [s for s in out.get("steps") or [] if s.get("step") == "seat_agent"]
    assert seat and seat[0].get("skipped") is True
