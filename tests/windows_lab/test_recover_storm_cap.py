"""Recover storm brake + transitional proof must not restart forever."""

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
    monkeypatch.setenv("OHUSH_FREEZE_RECOVER_STORM_MAX", "3")
    monkeypatch.setenv("OHUSH_FREEZE_STORM_HOLD_S", "900")
    monkeypatch.setenv("OHUSH_FREEZE_RECOVER_COOLDOWN_S", "90")
    ensure_data_layout(root)
    return root


def test_storm_hold_after_three_recovers(data_root: Path) -> None:
    from tools.windows_lab.desk_freeze import clear_freeze_baseline, recover_allowed

    iid = "Nougat32"
    for _ in range(3):
        clear_freeze_baseline(iid, root=data_root, bump_recover=True)
    gate = recover_allowed(iid, root=data_root)
    assert gate["allowed"] is False
    assert "storm_hold" in str(gate.get("why") or "") or gate.get("storm_hold")


def test_bump_false_does_not_double_count(data_root: Path) -> None:
    from tools.windows_lab.desk_freeze import clear_freeze_baseline, instance_freeze_stuck

    iid = "Nougat32"
    clear_freeze_baseline(iid, root=data_root, bump_recover=True)
    clear_freeze_baseline(iid, root=data_root, bump_recover=False)
    st = instance_freeze_stuck(iid, root=data_root)
    assert int(st.get("recover_count") or 0) == 1


def test_dump_dead_holds_over_schedule_retune() -> None:
    """Blind dump must not punch guide — that was the open_failed thrash."""
    from tools.windows_lab.touch_channel import triage_player_issue

    need = triage_player_issue(
        status="red",
        why="schedule_retune",
        on_correct=False,
        recording=False,
        health_ok=False,
        reason="dump_dead",
        ui_kind="dump_dead",
        schedule_action="retune",
    )
    assert need["need"] == "wait_observe"
    assert "dump_dead_hold" in str(need.get("detail") or "")
