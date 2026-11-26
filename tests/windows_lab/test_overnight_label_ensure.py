"""Overnight label keep-alive must not depend on a healthy desk tick."""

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


def test_ensure_spawns_when_lock_free(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import farm_ops as ops

    monkeypatch.setattr(
        ops,
        "release_for_overnight_label",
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
            "pid": 4242,
            "detail": "spawned",
        },
    )
    out = ops.ensure_overnight_label_running(
        data_root,
        sched={
            "mode": "overnight_verdict",
            "do_record": False,
            "do_label": True,
        },
        source="test",
    )
    assert out["ok"] is True
    assert out["active"] is True
    assert out["worker"]["pid"] == 4242
    assert out["worker"]["busy"] is False


def test_ensure_skips_day_capture(data_root: Path) -> None:
    from tools.windows_lab import farm_ops as ops

    out = ops.ensure_overnight_label_running(
        data_root,
        sched={"mode": "day_capture", "do_record": True, "do_label": False},
        source="test",
    )
    assert out["skipped"] is True
    assert out["reason"] == "not_overnight"


def test_tape_watchdog_hands_off_overnight(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import tape_watchdog as tw

    monkeypatch.setattr(
        tw,
        "acquire_watchdog_lock",
        lambda root=None: (True, {"pid": 1}),
    )
    monkeypatch.setattr(tw, "release_watchdog_lock", lambda root=None: None)
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.schedule_window",
        lambda root=None: {
            "mode": "overnight_verdict",
            "do_record": False,
            "do_label": True,
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.is_paused",
        lambda root=None: {"active": False, "booth": False},
    )
    called: list[str] = []

    def boom_freeze(*a, **k):
        called.append("freeze")
        raise AssertionError("freeze probes must not run in overnight label window")

    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate", boom_freeze
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_ops.ensure_overnight_label_running",
        lambda *a, **k: {"ok": True, "active": True, "source": "tape_watchdog"},
    )
    monkeypatch.setattr(
        tw,
        "evaluate_tape_health",
        lambda root=None, max_streams=None: {
            "want_record": False,
            "expected": 0,
            "live": 0,
            "gap": 0,
            "instances": [],
        },
    )
    out = tw.ensure_tape(root=data_root, start_missing=True)
    assert out.get("hands_off") is True
    assert out.get("overnight_label", {}).get("ok") is True
    assert called == []
