"""Desk deadlock gates: storm yield, honest freeze skip, lease hung age."""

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
    monkeypatch.setenv("OHUSH_FREEZE_RECOVER_STORM_MAX", "3")
    monkeypatch.setenv("OHUSH_FREEZE_STORM_HOLD_S", "900")
    monkeypatch.setenv("OHUSH_FREEZE_RECOVER_COOLDOWN_S", "90")
    monkeypatch.setenv("OHUSH_PIPELINE_LEASE_HUNG_S", "60")
    ensure_data_layout(root)
    return root


def test_storm_yield_allows_one_frozen_restart(data_root: Path) -> None:
    from tools.windows_lab.desk_freeze import (
        clear_freeze_baseline,
        mark_storm_yield_used,
        recover_allowed,
        _load_state,
        _save_state,
    )

    iid = "Nougat32"
    for _ in range(3):
        clear_freeze_baseline(iid, root=data_root, bump_recover=True)
    # Simulate still-frozen during storm hold.
    state = _load_state(data_root)
    row = dict((state.get("instances") or {}).get(iid) or {})
    row["stuck"] = True
    row["freeze_age_s"] = 120.0
    row["stuck_reason"] = "picture_frozen:120s>=60s"
    state.setdefault("instances", {})[iid] = row
    _save_state(state, data_root)

    gate = recover_allowed(iid, root=data_root)
    assert gate["allowed"] is True
    assert gate.get("storm_yield") is True
    assert "storm_yield" in str(gate.get("why") or "")

    mark_storm_yield_used(iid, root=data_root)
    gate2 = recover_allowed(iid, root=data_root)
    assert gate2["allowed"] is False
    assert "storm_hold" in str(gate2.get("why") or "")


def test_lease_hung_default_is_60s(data_root: Path) -> None:
    from tools.windows_lab.pipeline_lease import acquire_lease, reclaim_hung_lease, _lease_path

    iid = "Nougat32"
    acq = acquire_lease(iid, owner="test", purpose="schedule_retune", root=data_root, ttl_s=300)
    assert acq.get("ok") is True
    # Backdate acquisition so age ≈ 70s.
    path = _lease_path(data_root, iid)
    row = json.loads(path.read_text(encoding="utf-8"))
    row["until_unix"] = time.time() + 230.0  # ttl 300 → acquired ~70s ago
    row["ttl_s"] = 300.0
    path.write_text(json.dumps(row), encoding="utf-8")
    out = reclaim_hung_lease(iid, root=data_root)
    assert out.get("reclaimed") is True
    assert float(out.get("cap_s") or 0) == 60.0


def test_freeze_restart_skipped_not_named_restarted(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {"want": "ESPN_US", "named": True},
    )
    monkeypatch.setattr(
        sa, "_ensure_engine_adb", lambda instance_id, root: {"ok": True, "ready": True}
    )
    monkeypatch.setattr(
        sa,
        "_ensure_streamers_foreground",
        lambda instance_id, root, probe=None: {"ok": True, "action": "already_streamers"},
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "tape_ok": True,
            "session_id": "sess1",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {"place": "unknown", "player": False},
    )

    def fake_freeze(instance_id, root=None):
        return {
            "needs_recover": True,
            "stuck": True,
            "freeze_age_s": 90.0,
            "stuck_reason": "picture_frozen:90s>=60s",
        }

    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.instance_freeze_stuck", fake_freeze
    )

    def fake_restart(*a, **k):
        return {"ok": False, "skipped": True, "reason": "storm_hold:200s"}

    monkeypatch.setattr(
        "tools.windows_lab.desk_orchestrator.restart_frozen_take", fake_restart
    )
    monkeypatch.setattr(sa, "write_phase", lambda *a, **k: None)
    monkeypatch.setattr(sa, "clear_phase", lambda *a, **k: None)

    import tools.windows_lab.pipeline_lease as pl

    monkeypatch.setattr(pl, "lease_held", lambda *a, **k: {"held": False})
    monkeypatch.setattr(pl, "reclaim_hung_lease", lambda *a, **k: {"reclaimed": False})

    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out.get("action") == "skipped"
    assert "storm_hold" in str(out.get("reason") or "")
    assert out.get("action") != "freeze_restarted"
