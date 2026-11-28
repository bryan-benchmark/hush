"""LOCAL_FLAGSHIP must be big-DMA calls — not Evansville WEHT."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.us_locals import is_flagship_calls, is_local_flagship_id


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_flagship_calls_roster() -> None:
    assert is_flagship_calls("ABC", "WABC") is True
    assert is_flagship_calls("ABC", "KABC") is True
    assert is_flagship_calls("ABC", "WEHT") is False
    assert is_flagship_calls("ABC", "WCVB") is True
    assert is_local_flagship_id("ABC_LOCAL_FLAGSHIP") is True
    assert is_local_flagship_id("FOX_NEWS_US") is False


def test_pick_skips_non_flagship_wxow() -> None:
    from tools.windows_lab.streamers_open import _pick_channel_title

    titles = [
        "WI | LA CROSSE-EAU CLAIRE | ABC - WXOW",
        "NY | NEW YORK | ABC - WABC",
    ]
    pick = _pick_channel_title(
        titles, query="WABC", flagship_network="ABC"
    )
    assert pick is not None
    assert "WABC" in pick
    assert "WXOW" not in pick
    assert (
        _pick_channel_title(
            ["WI | LA CROSSE-EAU CLAIRE | ABC - WXOW"],
            query="ABC",
            flagship_network="ABC",
        )
        is None
    )


def test_restart_refuses_weht_as_abc_flagship(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """identity_already_on_network must not accept WEHT for ABC_LOCAL_FLAGSHIP."""
    from tools.windows_lab import desk_orchestrator as desk

    monkeypatch.setattr(desk, "get_lock", lambda *a, **k: None)
    monkeypatch.setattr(
        desk,
        "identity_on_air_health",
        lambda *a, **k: {
            "ok": True,
            "identity": {
                "network": "ABC",
                "calls": "WEHT",
                "ui_kind": "player_fullscreen",
            },
            "probe": {"ui_kind": "player_fullscreen"},
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda *a, **k: {
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "any_us_local": True,
            "local": {"network": "ABC"},
            "preferred_markets": ["New York", "Los Angeles"],
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.schedule_walk.open_assigned",
        lambda *a, **k: {"ok": False, "error": "section_miss"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.us_locals.open_local_for_shortcut",
        lambda *a, **k: {"ok": False, "error": "section_miss"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.us_locals.open_local",
        lambda *a, **k: {"ok": False, "error": "section_miss"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record",
        lambda **k: {"ok": False, "error": "should_not_start"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.capture_freeze_frame",
        lambda *a, **k: {"ok": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.compare_to_prev",
        lambda *a, **k: {"ok": False},
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.clear_freeze_baseline",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.off_air_gate.classify_off_air",
        lambda **k: {"off_air": False},
    )
    # Lease helpers no-op
    for name in (
        "acquire_lease",
        "release_lease",
        "renew_lease",
        "lease_held",
    ):
        monkeypatch.setattr(
            f"tools.windows_lab.pipeline_lease.{name}",
            lambda *a, **k: {"ok": True, "held": False}
            if name == "lease_held"
            else True,
            raising=False,
        )

    out = desk.restart_frozen_take(
        "Nougat32",
        root=data_root,
        minutes=20,
        channel_id="ABC_LOCAL_FLAGSHIP",
        why="schedule_retune",
        want_record=True,
    )
    steps = out.get("steps") or []
    refuse = [s for s in steps if s.get("step") == "refuse_non_flagship_identity"]
    assert refuse, steps
    assert (out.get("opened") or {}).get("ok") is not True
    # Fail-closed may start ON_AIR_CONTINUE — but must not stamp WEHT as flagship.
    assert not any(s.get("step") == "stamp_verified_channel" for s in steps)
    assert not any(
        s.get("step") == "stamp_deferred_local" and s.get("ok") for s in steps
    )


def test_live_tape_matching_session_holds_in_guide(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Matching session holds even if the dump still shows guide chrome."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "want": "ABC_LOCAL_FLAGSHIP",
            "named": True,
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa, "_ensure_adb", lambda instance_id, root: {"ok": True, "ready": True}
    )
    monkeypatch.setattr(
        sa,
        "_ensure_streamers_foreground",
        lambda instance_id, root=None, probe=None: {
            "ok": True,
            "action": "already_streamers",
            "place": "section_grid",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": True,
            "place": "section_grid",
            "player": False,
            "guide": True,
        },
    )
    sid = "streamers_20261126T220000Z_ABC_LOCAL_FLAGSHIP_Nougat32"
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": sid, "holder_pid": 1},
            "session_id": sid,
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
        },
    )
    retunes: list[str] = []
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: retunes.append("x") or {"ok": False, "reason": "should_not_reopen"},
    )

    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["action"] == "hold"
    assert retunes == []


def test_evaluate_no_green_without_tape() -> None:
    from tools.windows_lab.touch_channel import evaluate_player_status

    st = evaluate_player_status(
        assignment={
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "on_correct_channel": True,
            "action": "hold",
        },
        lock={},
        health={"ok": True, "reason": "verified_channel"},
        ui_kind="player_fullscreen",
    )
    assert st["status"] != "green"
    assert st["why"] == "not_recording"


def test_evaluate_local_dump_dead_not_green() -> None:
    from tools.windows_lab.touch_channel import evaluate_player_status

    st = evaluate_player_status(
        assignment={
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "on_correct_channel": True,
            "action": "hold",
        },
        lock={"session_id": "sess_live"},
        health={"ok": True},
        ui_kind="dump_dead",
    )
    assert st["status"] == "yellow"
    assert "local_unproven_ui" in st["why"]
