"""Host reboot policy — labeling defer + daily/RAM gates."""

from __future__ import annotations

import json
import sys
import time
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


def test_defers_when_labeling(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import host_reboot as hr

    hr.set_enabled(True, root=data_root, why="test")
    monkeypatch.setattr(
        hr,
        "labeling_busy",
        lambda root=None: {"busy": True, "held": True, "pid": 99, "phase": "hop"},
    )
    monkeypatch.setattr(hr, "free_ram_gb", lambda: 8.0)
    monkeypatch.setattr(hr, "in_daily_window", lambda now_et=None, root=None: True)
    monkeypatch.setattr(
        hr, "in_label_schedule_window", lambda now_et=None, root=None: False
    )
    out = hr.tick(root=data_root, dry_run=True)
    assert out["action"] == "deferred_labeling"
    state = json.loads((data_root / "farm" / "host_reboot_state.json").read_text(encoding="utf-8"))
    assert state["pending"]["defer"] == "labeling"


def test_settle_then_reboot_after_label(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import host_reboot as hr

    hr.set_enabled(True, root=data_root, why="test")
    state_path = data_root / "farm" / "host_reboot_state.json"
    state_path.write_text(
        json.dumps(
            {
                "pending": {
                    "why": "daily_0550_et",
                    "set_utc": "2026-11-25T10:00:00+00:00",
                    "defer": "labeling",
                },
                "label_clear_unix": time.time() - (hr.LABEL_SETTLE_MIN * 60 + 5),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        hr, "labeling_busy", lambda root=None: {"busy": False, "held": False}
    )
    monkeypatch.setattr(hr, "free_ram_gb", lambda: 8.0)
    out = hr.tick(root=data_root, dry_run=True)
    assert out.get("dry_run") is True
    assert "pending_after_label" in str(out.get("why") or "")


def test_ram_soft_reclaim_can_clear(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import host_reboot as hr

    hr.set_enabled(True, root=data_root, why="test")
    state_path = data_root / "farm" / "host_reboot_state.json"
    state_path.write_text(
        json.dumps({"ram_low_since_unix": time.time() - 700}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        hr, "labeling_busy", lambda root=None: {"busy": False, "held": False}
    )
    monkeypatch.setattr(hr, "in_daily_window", lambda now_et=None, root=None: False)
    monkeypatch.setattr(hr, "free_ram_gb", lambda: 0.5)
    monkeypatch.setattr(
        hr,
        "_soft_reclaim_ram",
        lambda root, recycle_engines=False: {
            "ok": True,
            "actions": [],
            "avail_gb_after": 3.0,
        },
    )
    out = hr.tick(root=data_root, dry_run=True)
    assert out["action"] == "soft_reclaim_cleared_ram"


def test_daily_defaults_after_label_window(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import host_reboot as hr

    monkeypatch.delenv("OHUSH_HOST_REBOOT_HOUR", raising=False)
    monkeypatch.delenv("OHUSH_HOST_REBOOT_MINUTE", raising=False)
    hour, minute = hr.daily_reboot_clock(data_root)
    assert (hour, minute) == (6, 10)


def test_skips_daily_inside_label_window_even_if_idle(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import host_reboot as hr

    hr.set_enabled(True, root=data_root, why="test", windows_reboot=True)
    monkeypatch.setattr(
        hr, "labeling_busy", lambda root=None: {"busy": False, "held": False}
    )
    monkeypatch.setattr(hr, "free_ram_gb", lambda: 16.0)
    monkeypatch.setattr(
        hr,
        "in_daily_window",
        lambda now_et=None, root=None: True,
    )
    monkeypatch.setattr(
        hr,
        "in_label_schedule_window",
        lambda now_et=None, root=None: True,
    )
    monkeypatch.setattr(
        hr,
        "daily_reboot_clock",
        lambda root=None: (5, 50),
    )
    out = hr.tick(root=data_root, dry_run=True)
    assert out["action"] == "skipped_label_window"
    assert str(out.get("why") or "").startswith("daily_")


def test_default_is_soft_not_windows(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import host_reboot as hr

    row = hr.set_enabled(True, root=data_root, why="test")
    assert row["enabled"] is True
    assert row["windows_reboot"] is False
    assert hr.windows_reboot_allowed(data_root) is False

    monkeypatch.setattr(
        hr, "labeling_busy", lambda root=None: {"busy": False, "held": False}
    )
    monkeypatch.setattr(hr, "free_ram_gb", lambda: 8.0)
    monkeypatch.setattr(
        hr,
        "_soft_reclaim_ram",
        lambda root, recycle_engines=False: {
            "ok": True,
            "actions": [{"recycle_stop": "x"}],
            "avail_gb_after": 10.0,
        },
    )
    out = hr.tick(root=data_root, dry_run=False, force_why="manual_soft")
    assert out.get("mode") == "soft"
    assert out.get("soft_recycled") is True
    assert out["action"] == "soft_recycle"
    assert out.get("rebooted") is False
