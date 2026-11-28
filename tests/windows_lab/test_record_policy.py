"""Always-record policy: tape outside 02–06 ET; password to escape."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.record_policy import (
    evaluate_record_policy,
    set_record_off_exception,
    verify_password,
)
from tools.windows_lab.touch_channel import evaluate_player_status, triage_player_issue

ET = ZoneInfo("America/New_York")


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    monkeypatch.setenv("OHUSH_RECORD_POLICY_PASSWORD", "test-secret")
    ensure_data_layout(root)
    return root


def test_must_record_afternoon(data_root: Path):
    afternoon = datetime(2026, 11, 23, 13, 50, tzinfo=ET)
    pol = evaluate_record_policy(afternoon, root=data_root)
    assert pol["must_record"] is True
    assert pol["label_window"] is False


def test_label_window_no_record(data_root: Path):
    night = datetime(2026, 11, 24, 3, 0, tzinfo=ET)
    pol = evaluate_record_policy(night, root=data_root)
    assert pol["must_record"] is False
    assert pol["label_window"] is True


def test_password_exception_allows_record_off(data_root: Path):
    afternoon = datetime(2026, 11, 23, 13, 50, tzinfo=ET)
    bad = set_record_off_exception(
        password="wrong", why="nope", root=data_root
    )
    assert bad["ok"] is False
    ok = set_record_off_exception(
        password="test-secret", why="owner watching", ttl_minutes=30, root=data_root
    )
    assert ok["ok"] is True
    pol = evaluate_record_policy(afternoon, root=data_root)
    assert pol["must_record"] is False
    assert pol["exception"]


def test_dump_dead_does_not_block_start_record():
    """Orchestrator failure mode: dump blind + picture ok must still start tape."""
    need = triage_player_issue(
        status="yellow",
        why="identity_on_air_healthy",
        on_correct=True,
        recording=False,
        health_ok=True,
        reason="identity_on_air_healthy",
        ui_kind="dump_dead",
        schedule_action="hold",
    )
    assert need["need"] == "start_record"

    st = evaluate_player_status(
        assignment={"action": "hold", "on_correct_channel": True, "hold_if_on_air": True},
        lock=None,
        health={"ok": True, "reason": "identity_on_air_healthy"},
        ui_kind="dump_dead",
    )
    assert st["triage_need"] == "start_record"
    assert st["recording"] is False


def test_verify_password(data_root: Path):
    assert verify_password("test-secret", root=data_root) is True
    assert verify_password("nope", root=data_root) is False
