"""Fleet node identity + snapshot health."""

from __future__ import annotations

import json
from pathlib import Path

from tools.windows_lab.fleet_node import (
    DEFAULT_MACHINE_ID,
    can_label,
    ensure_node,
    is_orchestrator,
    load_node,
    machine_id,
)
from tools.windows_lab.fleet_snapshot import snapshot_health


def test_ensure_node_lab1(tmp_path: Path) -> None:
    cfg = ensure_node(tmp_path)
    assert cfg["machine_id"] == DEFAULT_MACHINE_ID
    assert "orchestrator" in cfg["roles"]
    assert (tmp_path / "farm" / "node.json").is_file()
    assert machine_id(tmp_path) == "hush-lab-1"
    assert is_orchestrator(tmp_path)
    assert can_label(tmp_path)


def test_legacy_node_id_remap(tmp_path: Path) -> None:
    farm = tmp_path / "farm"
    farm.mkdir(parents=True)
    (farm / "node.json").write_text(
        json.dumps({"machine_id": "ohush-win-01", "roles": ["capture"]}),
        encoding="utf-8",
    )
    cfg = load_node(tmp_path)
    assert cfg["machine_id"] == "hush-lab-1"


def test_snapshot_health_green() -> None:
    assert (
        snapshot_health(
            {
                "tasks": {"OHushFarmLoop": "Ready"},
                "memory": {"ok": True, "allow_record": True},
                "stream_status": {"fleet": []},
                "booth": {"active": False},
            }
        )
        == "green"
    )


def test_snapshot_health_red_dead() -> None:
    assert (
        snapshot_health(
            {
                "tasks": {},
                "memory": {"ok": True, "allow_record": True},
                "stream_status": {"fleet": [{"root_cause": "capture_dead"}]},
                "booth": {"active": False},
            }
        )
        == "red"
    )
