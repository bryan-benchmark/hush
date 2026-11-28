"""Overnight label window must stop captures and power off Streamers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.farm_ops import release_for_overnight_label
from tools.windows_lab.scheduler import load_jobs, save_jobs


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_skips_when_booth_or_recording(data_root: Path):
    assert release_for_overnight_label(
        data_root, mode="overnight_verdict", do_record=False, booth=True
    )["reason"] == "booth_held"
    assert release_for_overnight_label(
        data_root, mode="overnight_verdict", do_record=True, booth=False
    )["reason"] == "do_record_true"
    assert release_for_overnight_label(
        data_root, mode="day_capture", do_record=False, booth=False
    )["reason"] == "not_overnight"


def test_stops_jobs_and_instances(data_root: Path, monkeypatch: pytest.MonkeyPatch):
    data = load_jobs(data_root)
    data["jobs"] = [
        {
            "job_id": "j1",
            "channel_id": "ESPN_US",
            "status": "started",
            "instance_id": "Nougat32",
            "session_id": "sess_espn",
            "pid": 4242,
        }
    ]
    save_jobs(data, data_root)

    stopped_jobs: list[dict] = []
    stopped_inst: list[str] = []

    def fake_stop_job(job, *, root=None, reason="stop"):
        stopped_jobs.append({"job_id": job.get("job_id"), "reason": reason})
        return {"ok": True, "killed_pids": [4242], "job_id": job.get("job_id")}

    monkeypatch.setattr(
        "tools.windows_lab.farm_ops.stop_job_capture", fake_stop_job
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.list_instances",
        lambda root=None: [
            {"id": "Nougat32", "engine": "Nougat32", "source_kind": "streamers", "enabled": True},
            {"id": "Nougat32_1", "engine": "Nougat32_1", "source_kind": "streamers", "enabled": True},
        ],
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.list_running_engines",
        lambda: ["Nougat32", "Nougat32_1"],
    )

    def fake_stop_bs(iid, *, root=None, hard=False, wait_sec=45.0):
        stopped_inst.append(iid)
        return {"ok": True, "method": "poweroff", "killed_hd_player_pids": [1], "instance_id": iid}

    monkeypatch.setattr("tools.windows_lab.instances.stop_bluestacks", fake_stop_bs)
    monkeypatch.setattr(
        "tools.windows_lab.farm_ops.get_lock",
        lambda *a, **k: {"session_id": "sess_espn"} if a[1] == "Nougat32" else None,
    )
    released: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.farm_ops.release",
        lambda kind, iid, root=None: released.append(iid),
    )

    out = release_for_overnight_label(
        data_root,
        mode="overnight_verdict",
        do_record=False,
        booth=False,
        stop_instances=True,
        execute=True,
    )
    assert out["ok"] is True
    assert out["skipped"] is False
    assert stopped_jobs == [{"job_id": "j1", "reason": "overnight_label_window"}]
    assert set(stopped_inst) == {"Nougat32", "Nougat32_1"}
    assert "Nougat32" in released
    jobs = load_jobs(data_root)["jobs"]
    assert jobs[0]["status"] == "completed"
    assert jobs[0]["closed_reason"] == "overnight_label_window"


def test_capacity_uses_measured_session_times(data_root: Path, monkeypatch: pytest.MonkeyPatch):
    from tools.windows_lab.farm_label_timing import overnight_window_capacity

    monkeypatch.setattr(
        "tools.windows_lab.instances.list_instances",
        lambda root=None: [
            {"id": "Nougat32", "enabled": True, "source_kind": "streamers"},
            {"id": "Nougat32_1", "enabled": True, "source_kind": "streamers"},
        ],
    )
    timing = {
        "by_session": {
            "a": {"complete": True, "total_s": 3600.0, "steps": {}},
            "b": {"complete": True, "total_s": 7200.0, "steps": {}},
            "c": {"complete": False, "total_s": 100.0, "steps": {}},
        },
        "by_step": {},
        "totals": {},
    }
    monkeypatch.setattr(
        "tools.windows_lab.farm_consensus.prepared_sessions",
        lambda root=None: ["a", "b", "c", "d"],
    )
    cap = overnight_window_capacity(data_root, timing=timing)
    # mean of complete a,b = 5400s → 3600/5400 = 0.666… sessions/h
    assert cap["session_mean_s"] == 5400.0
    assert cap["session_stats"]["n_complete"] == 2
    assert cap["core_2_6"]["budget_h"] == 4.0
    assert cap["full_2_16"]["budget_h"] == 14.0
    assert cap["capture_streams"] == 2
    assert "new_sessions_per_night" in cap["scale"]
    assert cap["backlog_sessions"] == 2  # c + d incomplete / missing timing


def test_dry_run_does_not_touch(data_root: Path, monkeypatch: pytest.MonkeyPatch):
    data = load_jobs(data_root)
    data["jobs"] = [
        {
            "job_id": "j2",
            "status": "started",
            "instance_id": "Nougat32",
            "session_id": "s2",
            "pid": 9,
        }
    ]
    save_jobs(data, data_root)
    monkeypatch.setattr(
        "tools.windows_lab.instances.list_instances",
        lambda root=None: [
            {"id": "Nougat32", "engine": "Nougat32", "source_kind": "streamers", "enabled": True}
        ],
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.list_running_engines", lambda: ["Nougat32"]
    )
    called = {"stop": 0}

    def boom(*a, **k):
        called["stop"] += 1
        raise AssertionError("should not stop on dry-run")

    monkeypatch.setattr("tools.windows_lab.farm_ops.stop_job_capture", boom)
    monkeypatch.setattr("tools.windows_lab.instances.stop_bluestacks", boom)
    out = release_for_overnight_label(
        data_root,
        mode="overnight_verdict",
        do_record=False,
        execute=False,
    )
    assert out["ok"] is True
    assert called["stop"] == 0
    assert out["stopped_jobs"][0]["dry_preview"] is True
    assert load_jobs(data_root)["jobs"][0]["status"] == "started"
