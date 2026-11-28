"""Clash board detects lock/job mismatch and refuse-on-live-capture."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.fleet_clash import (  # noqa: E402
    find_clashes,
    refuse_if_live_capture,
    write_clash_board,
)
from tools.windows_lab.locks import acquire  # noqa: E402
from tools.windows_lab.scheduler import save_jobs  # noqa: E402


def test_find_clash_starting_lock_job_scheduled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "tools.windows_lab.fleet_clash.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True)
    (tmp_path / "farm").mkdir(parents=True)
    (tmp_path / "schedules").mkdir(parents=True)
    save_jobs(
        {
            "jobs": [
                {
                    "job_id": "abc123",
                    "status": "scheduled",
                    "instance_id": "Nougat32",
                    "shortcut_id": "ESPN_US",
                }
            ]
        },
        tmp_path,
    )
    ok, _ = acquire(
        "streamers",
        "Nougat32",
        session_id="starting_abc123",
        job_id="abc123",
        root=tmp_path,
    )
    assert ok
    # Bypass normalize / list_instances — stub snapshot path via find on fixed ids
    monkeypatch.setattr(
        "tools.windows_lab.fleet_clash.list_instances",
        lambda root=None: [{"id": "Nougat32", "enabled": True}],
        raising=False,
    )
    # find_clashes imports list_instances from instances inside try
    monkeypatch.setattr(
        "tools.windows_lab.instances.list_instances",
        lambda root=None: [{"id": "Nougat32", "enabled": True}],
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.normalize_instance_id",
        lambda iid, root=None: iid,
    )
    clashes = find_clashes(tmp_path)
    codes = {c["code"] for c in clashes}
    assert "LOCK_STARTING_JOB_NOT_RUNNING" in codes
    board = write_clash_board(tmp_path)
    assert board["clash_n"] >= 1
    assert (tmp_path / "indexes" / "ADB_CLASH.md").is_file()


def test_refuse_live_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "tools.windows_lab.fleet_clash.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True)
    (tmp_path / "farm").mkdir(parents=True)
    (tmp_path / "schedules").mkdir(parents=True)
    save_jobs({"jobs": []}, tmp_path)
    monkeypatch.setattr(
        "tools.windows_lab.instances.normalize_instance_id",
        lambda iid, root=None: iid,
    )
    ok, _ = acquire(
        "streamers",
        "Nougat32_1",
        session_id="streamers_20261120T213416Z_ESPN_US_Nougat32_1",
        job_id="76f6",
        root=tmp_path,
    )
    assert ok
    blocked = refuse_if_live_capture("Nougat32_1", root=tmp_path, caller="test_census")
    assert blocked is not None
    assert blocked["error"] == "live_capture_lock"
    assert "REFUSED" in blocked["lesson"]
    log = (tmp_path / "indexes" / "adb_clash.jsonl").read_text(encoding="utf-8")
    assert "REFUSE_ADB_ON_LIVE_CAPTURE" in log
