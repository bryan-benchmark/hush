"""Daypart hierarchy: Labs label overnight; capture-only stays on."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.windows_lab.farm_loop import schedule_window
from tools.windows_lab.fleet_daypart import ensure_daypart, node_mode

ET = ZoneInfo("America/New_York")


def _write_node(root: Path, roles: list[str]) -> None:
    farm = root / "farm"
    farm.mkdir(parents=True, exist_ok=True)
    (farm / "node.json").write_text(
        json.dumps(
            {
                "machine_id": "test-node",
                "roles": roles,
                "label_gpu_allowed": "label" in roles,
            }
        ),
        encoding="utf-8",
    )
    ensure_daypart(root)


def test_lab_overnight_stops_record(tmp_path: Path) -> None:
    _write_node(tmp_path, ["orchestrator", "capture", "label"])
    now = datetime(2026, 11, 20, 3, 0, tzinfo=ET)
    sw = schedule_window(now, root=tmp_path)
    assert sw["do_record"] is False
    assert sw["do_label"] is True
    assert sw["label_start_hour_et"] == 2
    assert sw["label_end_hour_et"] == 6


def test_lab_day_captures(tmp_path: Path) -> None:
    _write_node(tmp_path, ["capture", "label"])
    now = datetime(2026, 11, 20, 14, 0, tzinfo=ET)
    sw = schedule_window(now, root=tmp_path)
    assert sw["do_record"] is True
    assert sw["mode"] == "day_capture"


def test_server_capture_only_at_3am(tmp_path: Path) -> None:
    _write_node(tmp_path, ["capture"])
    now = datetime(2026, 11, 20, 3, 0, tzinfo=ET)
    mode = node_mode(now, root=tmp_path)
    assert mode["mode"] == "capture_only"
    assert mode["do_record"] is True
    assert mode["do_label"] is False
    sw = schedule_window(now, root=tmp_path)
    assert sw["mode"] == "capture_only"
    assert sw["do_record"] is True
