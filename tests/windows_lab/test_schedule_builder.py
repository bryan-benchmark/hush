"""Schedule builder is its own cron; desk must not rebuild demand."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.schedule_builder import FOOLPROOF_RULES, validate_board


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_validate_board_precedence_and_cap(data_root: Path) -> None:
    board = {
        "source": "capture_plan",
        "override_active": False,
        "booking_active": False,
        "max_streams": 2,
        "assignments": [
            {"instance_id": "Nougat32", "channel_id": "CBS_LOCAL_FLAGSHIP"},
            {"instance_id": "Nougat32_1", "channel_id": "NBC_LOCAL_FLAGSHIP"},
        ],
        "timeline": [{"start": "x"}, {"start": "y"}],
    }
    out = validate_board(board)
    assert out["ok"] is True
    assert "override_over_booking_over_plan" in FOOLPROOF_RULES


def test_validate_accepts_now_chunk_without_override(data_root: Path) -> None:
    board = {
        "source": "now_chunk",
        "override_active": False,
        "booking_active": False,
        "max_streams": 2,
        "assignments": [
            {"instance_id": "Nougat32", "channel_id": "NBC_LOCAL_FLAGSHIP"},
            {"instance_id": "Nougat32_1", "channel_id": "CBS_LOCAL_FLAGSHIP"},
        ],
        "timeline": [{"start": "x"}],
    }
    out = validate_board(board)
    assert out["ok"] is True
    check = next(c for c in out["checks"] if c["rule"] == "override_over_booking_over_plan")
    assert check["ok"] is True
    assert check["source"] == "now_chunk"


def test_validate_rejects_duplicate_channels(data_root: Path) -> None:
    board = {
        "source": "capture_plan",
        "override_active": False,
        "booking_active": False,
        "max_streams": 2,
        "assignments": [
            {"instance_id": "A", "channel_id": "FOX_NEWS_US"},
            {"instance_id": "B", "channel_id": "FOX_NEWS_US"},
        ],
        "timeline": [{"start": "x"}],
    }
    out = validate_board(board)
    assert out["ok"] is False


def test_rerun_forces_a_fresh_call(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import schedule_builder

    seen: dict = {}

    def fake(**kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(schedule_builder, "revise_schedule", fake)
    assert schedule_builder.main(["rerun"]) == 0
    assert seen["research"] is True
    assert seen["research_force"] is True
    assert seen["force_rebuild"] is True
