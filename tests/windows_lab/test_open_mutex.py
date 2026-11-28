"""Fleet open mutex — one guide open at a time."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.open_mutex import (  # noqa: E402
    acquire_open,
    force_clear,
    get_hold,
    open_held,
    release_open,
    skip_adb_reason,
)


def test_acquire_blocks_second_fleet_open(tmp_path: Path):
    a = acquire_open("Nougat32", job_id="job_a", root=tmp_path, ttl_s=60)
    assert a["ok"] is True
    assert open_held(root=tmp_path) is True
    b = acquire_open("Nougat32_1", job_id="job_b", root=tmp_path, ttl_s=60)
    assert b["ok"] is False
    assert b["error"] == "open_mutex_held"
    assert skip_adb_reason("Nougat32_1", root=tmp_path)
    release_open("Nougat32", job_id="job_a", root=tmp_path)
    assert open_held(root=tmp_path) is False
    c = acquire_open("Nougat32_1", job_id="job_b", root=tmp_path, ttl_s=60)
    assert c["ok"] is True
    force_clear(root=tmp_path)
    assert get_hold(root=tmp_path) is None


def test_same_job_refreshes(tmp_path: Path):
    a = acquire_open("Nougat32", job_id="job_a", root=tmp_path, ttl_s=60)
    assert a["ok"] is True
    b = acquire_open("Nougat32", job_id="job_a", root=tmp_path, ttl_s=60)
    assert b["ok"] is True
    assert b.get("refreshed") is True
