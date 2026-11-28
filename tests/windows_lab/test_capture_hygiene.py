"""Capture hygiene: one holder, creds probe, finalize."""

from __future__ import annotations

import json
from pathlib import Path

from tools.windows_lab import capture_hygiene


def test_refuse_duplicate_when_holder_alive(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout", lambda root=None: tmp_path
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "streamers_x", "holder_pid": 111},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._holder_alive",
        lambda lock: True,
    )
    why = capture_hygiene.refuse_duplicate_start("Nougat32", root=tmp_path, self_pid=999)
    assert why and "holder_pid=111" in why


def test_refuse_allows_self_when_no_lock(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout", lambda root=None: tmp_path
    )
    monkeypatch.setattr("tools.windows_lab.locks.get_lock", lambda *a, **k: None)
    assert (
        capture_hygiene.refuse_duplicate_start("Nougat32", root=tmp_path, self_pid=999)
        is None
    )


def test_reclaim_kills_non_holder(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout", lambda root=None: tmp_path
    )
    monkeypatch.setattr(
        capture_hygiene,
        "find_duplicate_session_starts",
        lambda root=None: {
            "ok": False,
            "issues": [
                {
                    "instance_id": "Nougat32",
                    "why": "multiple_session_starts",
                    "holder_pid": 100,
                    "pids": [100, 200],
                    "rows": [
                        {"pid": 100, "instance_id": "Nougat32"},
                        {"pid": 200, "instance_id": "Nougat32"},
                    ],
                }
            ],
        },
    )
    killed_pids: list[int] = []

    def fake_run(cmd, **k):
        if "taskkill" in cmd:
            killed_pids.append(int(cmd[cmd.index("/PID") + 1]))

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(capture_hygiene.subprocess, "run", fake_run)
    monkeypatch.setattr(capture_hygiene, "_emit", lambda *a, **k: None)
    out = capture_hygiene.reclaim_orphan_session_starts(root=tmp_path, kill=True)
    assert killed_pids == [200]
    assert out["kept"][0]["pid"] == 100


def test_finalize_ships_and_imports(monkeypatch, tmp_path: Path) -> None:
    sess = tmp_path / "authorized_sources" / "streamers_fin"
    sess.mkdir(parents=True)
    (sess / "meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout", lambda root=None: tmp_path
    )
    monkeypatch.setattr(
        capture_hygiene,
        "check_cloud_creds",
        lambda root=None, page=True: {"ok": True, "mode": "sa"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.chunk_ship.ship_pending",
        lambda *a, **k: {"ok": True, "queued": ["audio_0000.wav"]},
    )
    monkeypatch.setattr(
        "tools.windows_lab.schedule_audit.inspect_session",
        lambda sid, root=None, **k: {"ok": True, "verdict": "healthy_complete"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_import.import_session",
        lambda *a, **k: {"ok": True, "take_name": "t1"},
    )
    monkeypatch.setattr(capture_hygiene, "_emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.notify.notify",
        lambda *a, **k: {"ok": True},
    )
    out = capture_hygiene.finalize_session_take(sess, root=tmp_path, import_to_farm=True)
    assert out["ship"]["queued"] == ["audio_0000.wav"]
    assert out["import"]["ok"] is True
    meta = json.loads((sess / "meta.json").read_text(encoding="utf-8"))
    assert meta.get("finalize", {}).get("import_ok") is True
