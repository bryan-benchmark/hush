"""Dump-sick gate: no guide search / local retune while circuit or streak is hot."""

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


def test_guide_blocked_by_dump_circuit(data_root: Path) -> None:
    from tools.windows_lab.ui_dump import _set_inst_row, guide_blocked_by_dump

    _set_inst_row(
        data_root,
        "Nougat32",
        {
            "streak": 4,
            "circuit": "open",
            "last_reason": "empty_hierarchy",
        },
    )
    gate = guide_blocked_by_dump("Nougat32", root=data_root)
    assert gate["blocked"] is True
    assert gate["circuit"] == "open"


def test_guide_blocked_clear_when_healthy(data_root: Path) -> None:
    from tools.windows_lab.ui_dump import guide_blocked_by_dump

    gate = guide_blocked_by_dump("Nougat32", root=data_root)
    assert gate["blocked"] is False


def test_us_locals_skips_when_dump_blocked(data_root: Path) -> None:
    from tools.windows_lab.ui_dump import _set_inst_row
    from tools.windows_lab.us_locals import open_local

    _set_inst_row(
        data_root,
        "Nougat32",
        {"streak": 3, "circuit": "open", "last_reason": "adb_refuse"},
    )
    out = open_local("FOX", instance_id="Nougat32", root=data_root)
    assert out.get("skipped") is True
    assert out.get("error") == "guide_blocked_by_dump"


def test_soft_empty_streak_does_not_block_guide(data_root: Path) -> None:
    from tools.windows_lab.ui_dump import (
        guide_blocked_by_dump,
        record_dump_failure,
        get_circuit,
    )

    # Soft empty never opens hard circuit and must not forever-block retunes.
    inst = {"id": "Nougat32"}
    for _ in range(5):
        record_dump_failure(
            inst, reason="empty_hierarchy", root=data_root, classify_hang=False
        )
    gate = guide_blocked_by_dump("Nougat32", root=data_root)
    assert gate["blocked"] is False
    assert int(gate.get("soft_empty_streak") or 0) >= 3
    assert str(get_circuit(inst, root=data_root).get("circuit")) == "closed"


def test_hard_dump_streak_blocks_guide(data_root: Path) -> None:
    from tools.windows_lab.ui_dump import guide_blocked_by_dump, record_dump_failure

    inst = {"id": "Nougat32"}
    for _ in range(3):
        record_dump_failure(
            inst, reason="adb_refuse", root=data_root, classify_hang=False
        )
    gate = guide_blocked_by_dump("Nougat32", root=data_root)
    assert gate["blocked"] is True
