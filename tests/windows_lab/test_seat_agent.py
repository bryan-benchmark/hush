"""Seat agent — board want + session-bound hold."""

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


def test_board_want_reads_assignment(data_root: Path) -> None:
    from tools.windows_lab.recording_schedule import schedule_path
    import json

    schedule_path(data_root).write_text(
        json.dumps(
            {
                "assignments": [
                    {
                        "instance_id": "Nougat32",
                        "channel_id": "CNN_US",
                        "action": "retune",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    from tools.windows_lab.seat_agent import board_want

    w = board_want("Nougat32", root=data_root)
    assert w["want"] == "CNN_US"
    assert w["named"] is True


def test_on_want_requires_proven_stamp_not_session_label(
    data_root: Path,
) -> None:
    from tools.windows_lab.heartbeat_fix import (
        read_verified_channel,
        stamp_verified_channel,
    )
    from tools.windows_lab.seat_agent import _on_want

    # Session label alone (FOX in sid) is not enough without a stamp.
    assert (
        _on_want(
            "Nougat32",
            "FOX_LOCAL_FLAGSHIP",
            "streamers_20261126T230000Z_FOX_LOCAL_FLAGSHIP_Nougat32",
            root=data_root,
        )
        is False
    )
    stamp_verified_channel(
        "Nougat32",
        "CNN_US",
        root=data_root,
        via="test",
        session_id="sess_a",
        require_identity=False,
    )
    assert _on_want("Nougat32", "CNN_US", "sess_a", root=data_root) is True
    assert _on_want("Nougat32", "CNN_US", "sess_b", root=data_root) is False
    assert _on_want("Nougat32", "FOX_NEWS_US", "sess_a", root=data_root) is False
    # Live session with no matching stamp session → not fresh.
    v = read_verified_channel("Nougat32", root=data_root, session_id="sess_new")
    assert v["fresh"] is False


def test_legacy_stamp_without_session_not_fresh_for_live_sid(
    data_root: Path,
) -> None:
    from tools.windows_lab.heartbeat_fix import (
        read_verified_channel,
        stamp_verified_channel,
    )

    stamp_verified_channel(
        "Nougat32",
        "ESPN_US",
        root=data_root,
        via="legacy",
        require_identity=False,
    )
    v = read_verified_channel("Nougat32", root=data_root, session_id="sess_live")
    assert v["fresh"] is False
    # No session filter still allows age-based freshness for tools that omit it.
    v2 = read_verified_channel("Nougat32", root=data_root)
    assert v2["fresh"] is True


def test_reclaim_hung_lease(data_root: Path) -> None:
    import json
    import time
    from tools.windows_lab.pipeline_lease import (
        _lease_path,
        lease_held,
        reclaim_hung_lease,
    )

    path = _lease_path(data_root, "Nougat32")
    path.write_text(
        json.dumps(
            {
                "instance_id": "Nougat32",
                "owner": "restart_frozen_take:1",
                "purpose": "schedule_retune",
                "pid": 1,
                "ttl_s": 180,
                "until_unix": time.time() + 30,
            }
        ),
        encoding="utf-8",
    )
    # Age ≈ 150s (until - ttl) → hung at cap 120
    out = reclaim_hung_lease("Nougat32", root=data_root, max_age_s=120.0)
    assert out["reclaimed"] is True
    assert lease_held("Nougat32", root=data_root).get("held") is False


def test_beachball_hold_punches_guide_drift(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stamp+tape say WANT but guide chrome → punch FS; do not reopen."""
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel
    from tools.windows_lab import seat_agent as sa

    stamp_verified_channel(
        "Nougat32",
        "FOX_NEWS_US",
        root=data_root,
        via="test",
        session_id="sess_live",
        require_identity=False,
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "FOX_NEWS_US",
            "want": "FOX_NEWS_US",
            "named": True,
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": "sess_live", "holder_pid": 1},
            "session_id": "sess_live",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
        },
    )
    monkeypatch.setattr(
        sa,
        "_ensure_adb",
        lambda instance_id, root: {"ok": True, "ready": True},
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
            "dump_ok": True,
            "texts_head": ["US NEWS", "US: CNN"],
            "obs": {"place": "section_grid", "texts": ["US NEWS"]},
        },
    )
    fs_calls: list[str] = []

    def _fs(instance_id, want=None, root=None, probe=None):
        fs_calls.append(str(want or ""))
        return {
            "ok": True,
            "action": "double_open",
            "place": "player_fullscreen",
        }

    monkeypatch.setattr(sa, "ensure_fullscreen", _fs)
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: {"ok": False, "reason": "should_not_reopen"},
    )
    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["ok"] is True
    assert out["action"] == "hold"
    assert out.get("reason") == "stamp_fullscreen_punched"
    assert fs_calls == ["FOX_NEWS_US"]
    assert any(s.get("step") == "fullscreen" for s in out["steps"])


def test_chaos_disruptor_names_registered() -> None:
    from tools.windows_lab.seat_chaos import DISRUPTORS

    for name in ("open_guide", "back_spam", "wrong_section", "home"):
        assert name in DISRUPTORS


def test_chaos_round_calls_reconcile_after_mess(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between orchestrator calls: mess UI, then reconcile must run and report."""
    import tools.windows_lab.seat_agent as sa
    from tools.windows_lab import seat_chaos as sc

    calls: list[str] = []

    def _mess(instance_id: str, *, root=None):
        calls.append("mess")
        return {"op": "open_guide", "ok": True, "place": "guide"}

    monkeypatch.setattr(sc, "DISRUPTORS", {"open_guide": _mess})
    monkeypatch.setattr(
        sc,
        "_wait_lease_clear",
        lambda instance_id, root, timeout_s=90.0: {"ok": True, "wait_s": 0.0},
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "want": "FOX_NEWS_US",
            "named": True,
            "channel_id": "FOX_NEWS_US",
            "assignment": {},
        },
    )

    def _rec(instance_id, **kwargs):
        calls.append("reconcile")
        time.sleep(0.05)
        return {
            "ok": True,
            "action": "recovered",
            "place": "player",
            "steps": [{"step": "ensure_fullscreen", "ok": True}],
        }

    import time

    monkeypatch.setattr(sa, "reconcile_seat", _rec)
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "tape_ok": True,
            "session_id": "s1",
            "recording": True,
            "audio_ok": True,
            "lock": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "place": "player",
            "player": True,
            "guide": False,
        },
    )
    monkeypatch.setattr(
        sa,
        "_on_want",
        lambda instance_id, want, session_id, root: True,
    )

    out = sc.run_chaos_round("Nougat32", disrupt="open_guide", root=data_root, budget_s=30.0)
    assert calls == ["mess", "reconcile"]
    assert out["ok"] is True
    assert out["disrupt"] == "open_guide"
    assert out["after"]["on_want"] is True
    assert out["recover_s"] >= 0.05
    assert out["under_budget"] is True
    assert out["root_cause"] is None
    assert "lesson" in out
    board = sc.load_scoreboard(root=data_root)
    assert "open_guide" in (board.get("by_disrupt") or {})
    assert (board["by_disrupt"]["open_guide"].get("best_ok_s") or 0) > 0


def test_chaos_failure_root_causes(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recover fail is a desk defect with a named primary gate — not a soft skip."""
    import tools.windows_lab.seat_agent as sa
    from tools.windows_lab import seat_chaos as sc

    monkeypatch.setattr(
        sc,
        "DISRUPTORS",
        {
            "back_spam": lambda instance_id, root=None: {
                "op": "back_spam",
                "ok": True,
                "place": "guide",
            }
        },
    )
    monkeypatch.setattr(
        sc,
        "_wait_lease_clear",
        lambda instance_id, root, timeout_s=90.0: {"ok": True, "wait_s": 0.0},
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "want": "FOX_NEWS_US",
            "named": True,
            "channel_id": "FOX_NEWS_US",
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "reconcile_seat",
        lambda instance_id, **kwargs: {
            "ok": False,
            "action": "skipped",
            "reason": "open_failed_keep_prior_tape",
            "steps": [{"step": "retune", "ok": False, "opened": False}],
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "tape_ok": False,
            "session_id": None,
            "recording": False,
            "audio_ok": False,
            "lock": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "place": "section_grid",
            "player": False,
            "guide": True,
        },
    )
    monkeypatch.setattr(
        sa,
        "_on_want",
        lambda instance_id, want, session_id, root: False,
    )

    out = sc.run_chaos_round("Nougat32", disrupt="back_spam", root=data_root)
    assert out["ok"] is False
    assert out["root_cause"] is not None
    assert out["root_cause"]["primary"] in {
        "open_failed_keep_prior_tape",
        "tape_still_dark",
        "stamp_or_channel_mismatch",
        "stuck_ui:section_grid",
    }
    assert "desk defect" in (out["root_cause"].get("severity") or "").lower()


def test_diagnose_names_lease_and_adb() -> None:
    from tools.windows_lab.seat_chaos import diagnose_recover_failure

    d = diagnose_recover_failure(
        disrupt="home",
        mess={"place": "bluestacks_home"},
        mid={"place": "bluestacks_home"},
        rec={
            "action": "failed",
            "reason": "adb_dead",
            "steps": [{"step": "adb", "ok": False}],
        },
        after={"tape_ok": False, "on_want": False, "place": "bluestacks_home"},
    )
    assert d["primary"] == "adb_dead"
    assert "streamers_not_foreground" in d["reasons"]


def test_proven_player_place_locals() -> None:
    from tools.windows_lab.seat_agent import _needs_fullscreen, _proven_player_place

    assert _proven_player_place("player_fullscreen", local=True) is True
    assert _proven_player_place("player", local=True) is True
    assert _proven_player_place("player_chrome", local=True) is False
    assert _proven_player_place("dump_dead", local=True) is False
    assert _proven_player_place("section_grid", local=True) is False
    assert _proven_player_place("dump_dead", local=False) is False
    assert _needs_fullscreen("section_grid") is True
    assert _needs_fullscreen("player_chrome") is True
    assert _needs_fullscreen("player_fullscreen") is False


def test_retune_want_escapes_section_grid_then_retries(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stuck section_grid open miss → escape chrome → one retry open."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    opens: list[str] = []

    def _probe(instance_id, root):
        return {
            "ok": True,
            "place": "section_grid",
            "player": False,
            "guide": True,
            "texts_head": ["US CBS SECTION", "KTVT"],
            "obs": {"place": "section_grid", "texts": ["US CBS SECTION"]},
        }

    monkeypatch.setattr(sa, "_probe_ui", _probe)
    monkeypatch.setattr(
        sa,
        "_escape_stuck_open_chrome",
        lambda instance_id, root, place: {
            "ok": True,
            "action": "escape_stuck_chrome",
            "backs": 2,
            "place": "guide",
            "was": place,
        },
    )
    monkeypatch.setattr(sa, "_schedule_open_fail_n", lambda instance_id, root: 0)
    monkeypatch.setattr(
        sa,
        "_force_relaunch_streamers",
        lambda instance_id, root: (_ for _ in ()).throw(AssertionError("no relaunch yet")),
    )
    monkeypatch.setattr(sa, "_arm_open_hold", lambda *a, **k: None)
    monkeypatch.setattr(sa, "_clear_retune_cooldown", lambda *a, **k: None)
    monkeypatch.setattr(sa, "write_phase", lambda *a, **k: None)
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {"session_id": None, "tape_ok": False},
    )
    monkeypatch.setattr(sa, "_guide_chrome_visible", lambda probe: True)

    def _open(instance_id, channel_id, root=None):
        opens.append(channel_id)
        if len(opens) == 1:
            return {"ok": False, "error": "no_match", "skipped": False}
        return {"ok": True, "selected_title": "CBS", "skipped": False}

    monkeypatch.setattr(
        "tools.windows_lab.schedule_walk.open_assigned",
        _open,
    )
    steps: list[dict] = []
    out = sa._retune_want(
        "Nougat32",
        "CBS_LOCAL_FLAGSHIP",
        root=data_root,
        minutes=20,
        steps=steps,
        why="schedule_retune",
    )
    assert out["ok"] is True
    assert opens == ["CBS_LOCAL_FLAGSHIP", "CBS_LOCAL_FLAGSHIP"]
    assert any(s.get("step") == "escape_stuck_chrome" for s in steps)


def test_board_channel_opens_when_tape_is_a_different_local(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Board says NBC and the tape is CBS: open NBC. Do not keep the old local."""
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel
    from tools.windows_lab import seat_agent as sa

    stamp_verified_channel(
        "Nougat32_1",
        "CBS_LOCAL_FLAGSHIP",
        root=data_root,
        via="test",
        session_id="sess_cbs",
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "NBC_LOCAL_FLAGSHIP",
            "want": "NBC_LOCAL_FLAGSHIP",
            "named": True,
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": "sess_cbs", "holder_pid": 1},
            "session_id": "sess_cbs",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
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
            "place": "player",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": True,
            "place": "player_fullscreen",
            "player": True,
            "guide": False,
        },
    )
    retune_calls: list[str] = []

    def _open(*a, **k):
        retune_calls.append("retune")
        return {
            "ok": True,
            "fullscreen": {"ok": True, "place": "player_fullscreen"},
            "opened": {
                "ok": True,
                "selected_title": "LAT: NBC",
                "local_network": "NBC",
                "network": "NBC",
                "ui_kind": "player",
            },
        }

    monkeypatch.setattr(sa, "_retune_want", _open)
    monkeypatch.setattr(
        sa,
        "ensure_fullscreen",
        lambda instance_id, want=None, root=None, probe=None: {
            "ok": True,
            "place": "player_fullscreen",
        },
    )
    nbc_sid = "streamers_20261126T220000Z_NBC_LOCAL_FLAGSHIP_Nougat32_1"
    monkeypatch.setattr(
        sa,
        "_cutover_named_tape",
        lambda *a, **k: {"ok": True, "session_id": nbc_sid, "channel_id": "NBC_LOCAL_FLAGSHIP"},
    )

    def _live_after_cut(instance_id, root):
        if retune_calls:
            return {
                "lock": {"session_id": nbc_sid, "holder_pid": 2},
                "session_id": nbc_sid,
                "recording": True,
                "audio_ok": True,
                "tape_ok": True,
            }
        return {
            "lock": {"session_id": "sess_cbs", "holder_pid": 1},
            "session_id": "sess_cbs",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
        }

    monkeypatch.setattr(sa, "_live_session", _live_after_cut)
    out = sa.reconcile_seat("Nougat32_1", root=data_root, want_record=True)
    assert out["action"] == "retuned"
    assert out["want"] == "NBC_LOCAL_FLAGSHIP"
    assert retune_calls == ["retune"]


def test_local_dump_dead_holds_when_session_matches(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Matching session + empty dump: hold. Do not thrash fullscreen or reopen."""
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    stamp_verified_channel(
        "Nougat32_1",
        "CBS_LOCAL_FLAGSHIP",
        root=data_root,
        via="test",
        session_id="sess_x",
        require_identity=False,
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "want": "CBS_LOCAL_FLAGSHIP",
            "named": True,
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": "sess_x", "holder_pid": 1},
            "session_id": "sess_x",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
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
            "place": "dump_dead",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": False,
            "place": "dump_dead",
            "player": False,
            "guide": False,
        },
    )
    monkeypatch.setattr(
        sa,
        "_on_want",
        lambda instance_id, want, session_id, root=None: True,
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate",
        lambda *a, **k: {
            "frozen_now": False,
            "needs_recover": False,
            "freeze_age_s": 0.0,
        },
    )
    opened: list[str] = []
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: opened.append("open") or {"ok": False},
    )
    out = sa.reconcile_seat(
        "Nougat32_1", root=data_root, want_record=True, max_recover_attempts=2
    )
    assert out["ok"] is True
    assert out["action"] == "hold"
    assert opened == []


def test_dark_seat_opens_through_cooldown(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dark seat with guide visible: one open. Cooldown is not a hard skip."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    sa._set_retune_cooldown(
        "Nougat32_1",
        root=data_root,
        want="CBS_LOCAL_FLAGSHIP",
        reason="beachball_exhausted",
        seconds=120.0,
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "want": "CBS_LOCAL_FLAGSHIP",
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
            "texts_head": ["All channels", "US CBS SECTION"],
        },
    )
    retunes: list[str] = []

    def _open(*a, **k):
        retunes.append("open")
        return {
            "ok": True,
            "skipped": False,
            "opened": {
                "ok": True,
                "selected_title": "LAT: CBS",
                "local_network": "CBS",
                "network": "CBS",
                "ui_kind": "player",
            },
        }

    monkeypatch.setattr(sa, "_retune_want", _open)
    taped = {"ok": False}
    sid = "streamers_20261126T220000Z_CBS_LOCAL_FLAGSHIP_Nougat32_1"

    def _start(**kwargs):
        taped["ok"] = True
        return {"ok": True, "pid": 99, "session_id": sid}

    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record", _start
    )
    monkeypatch.setattr(
        sa,
        "ensure_fullscreen",
        lambda instance_id, want=None, root=None, probe=None: {
            "ok": True,
            "place": "player_fullscreen",
        },
    )
    monkeypatch.setattr(sa, "_stamp_cutover", lambda *a, **k: {"ok": True})

    def _live(instance_id, root):
        if taped["ok"]:
            return {
                "lock": {"session_id": sid, "holder_pid": 99},
                "session_id": sid,
                "recording": True,
                "audio_ok": True,
                "tape_ok": True,
            }
        return {
            "lock": None,
            "session_id": None,
            "recording": False,
            "audio_ok": False,
            "tape_ok": False,
        }

    monkeypatch.setattr(sa, "_live_session", _live)
    out = sa.reconcile_seat("Nougat32_1", root=data_root, want_record=True)
    assert out.get("reason") != "local_retune_cooldown"
    assert retunes == ["open"]
    assert out.get("action") == "retuned"

def test_silent_player_awaits_guide_text(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty dump after one Back: keep rolling tape; do not run call-sign search."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "FOX_NEWS_US",
            "want": "FOX_NEWS_US",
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
            "place": "dump_dead",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": False,
            "place": "dump_dead",
            "player": False,
            "guide": False,
            "texts_head": [],
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": "sess_abc", "holder_pid": 1},
            "session_id": "sess_abc",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
        },
    )
    monkeypatch.setattr(
        sa,
        "_reveal_guide_once",
        lambda instance_id, root=None: {
            "ok": True,
            "place": "dump_dead",
            "player": False,
            "guide": False,
            "texts_head": [],
            "texts": [],
        },
    )
    opens: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.streamers_open.open_shortcut",
        lambda *a, **k: opens.append("open") or {"ok": True},
    )
    out = sa.reconcile_seat("Nougat32_1", root=data_root, want_record=True)
    assert out["ok"] is False
    assert out["action"] == "failed"
    assert out.get("reason") == "awaiting_guide_text"
    assert out.get("tape_kept") is True
    assert opens == []


def test_prove_then_stamp_before_tape(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named seat: prove chrome before fullscreen/stamp; no record-first."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "want": "CBS_LOCAL_FLAGSHIP",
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
            "texts_head": ["US NEWS", "LAT: CBS"],
        },
    )
    tape_calls: list[dict] = []
    sid = "streamers_x_CBS_LOCAL_FLAGSHIP_Nougat32"

    def _start(**k):
        tape_calls.append(k)
        return {"ok": True, "session_id": sid}

    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record", _start
    )
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: {
            "ok": True,
            "skipped": False,
            "opened": {
                "ok": True,
                "selected_title": "LAT: CBS",
                "local_network": "CBS",
                "network": "CBS",
                "ui_kind": "player",
            },
        },
    )
    monkeypatch.setattr(
        sa,
        "ensure_fullscreen",
        lambda *a, **k: {"ok": True, "action": "already_player", "place": "player"},
    )
    stamped: list[dict] = []

    def _stamp(*a, **k):
        stamped.append(k)
        return {"ok": True, "session_id": sid}

    monkeypatch.setattr(sa, "_stamp_cutover", _stamp)
    # observe → after fullscreen still dark → after tape_start live
    dark = {
        "lock": None,
        "session_id": None,
        "recording": False,
        "audio_ok": False,
        "tape_ok": False,
    }
    live_row = {
        "lock": {"session_id": sid},
        "session_id": sid,
        "recording": True,
        "audio_ok": True,
        "tape_ok": True,
    }
    lives = iter([dark, dark, live_row])
    monkeypatch.setattr(sa, "_live_session", lambda *a, **k: next(lives))

    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["ok"] is True
    assert out["action"] == "retuned"
    assert any(s.get("step") == "prove" and s.get("ok") for s in out["steps"])
    assert not any(s.get("step") == "tape_start_first" for s in out["steps"])
    assert tape_calls  # tape only after prove + fullscreen
    assert stamped


def test_identity_unproven_fails_loud(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Open that lands on wrong chrome does not stamp or claim retuned."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "want": "CBS_LOCAL_FLAGSHIP",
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
            "texts_head": ["US NEWS"],
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": None,
            "session_id": None,
            "recording": False,
            "audio_ok": False,
            "tape_ok": False,
        },
    )
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: {
            "ok": True,
            "opened": {
                "ok": True,
                "selected_title": "LAT: FOX",
                "local_network": "FOX",
                "network": "FOX",
                "ui_kind": "player",
            },
        },
    )
    fs_calls: list[str] = []
    monkeypatch.setattr(
        sa,
        "ensure_fullscreen",
        lambda *a, **k: fs_calls.append("fs")
        or {"ok": True, "place": "player"},
    )
    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["ok"] is False
    assert out["reason"] == "identity_unproven"
    assert fs_calls == []  # fullscreen only after prove
    assert any(s.get("step") == "prove_retry" for s in out["steps"])


def test_open_failed_does_not_claim_schedule_ok(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prior tape may roll, but open miss is failed — not healthy recording."""
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "FOX_LOCAL_FLAGSHIP",
            "want": "FOX_LOCAL_FLAGSHIP",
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
            "place": "dump_dead",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": False,
            "place": "dump_dead",
            "player": False,
            "guide": False,
            "texts_head": [],
        },
    )
    sid = "streamers_20261126T230000Z_FOX_LOCAL_FLAGSHIP_Nougat32"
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
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: {
            "ok": False,
            "skipped": True,
            "reason": "awaiting_guide_text",
            "opened": {},
        },
    )
    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["ok"] is False
    assert out["action"] == "failed"
    assert out.get("tape_kept") is True
    assert out["reason"] == "awaiting_guide_text"


def test_dead_audio_lock_is_reclaimed_not_held(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock + stopped audio must not stamp-hold — reclaim then open."""
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    stamp_verified_channel(
        "Nougat32_1",
        "ABC_LOCAL_FLAGSHIP",
        root=data_root,
        via="test",
        session_id="sess_dead",
        require_identity=False,
    )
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
    phase = {"reclaimed": False}

    def _live(instance_id, root):
        if not phase["reclaimed"]:
            return {
                "lock": {"session_id": "sess_dead", "holder_pid": 9},
                "session_id": "sess_dead",
                "recording": True,
                "audio_ok": False,
                "audio_why": "audio_state:stopped",
                "tape_ok": False,
            }
        if phase.get("taping"):
            return {
                "lock": {"session_id": "sess_new", "holder_pid": 2},
                "session_id": "sess_new",
                "recording": True,
                "audio_ok": True,
                "tape_ok": True,
            }
        return {
            "lock": None,
            "session_id": None,
            "recording": False,
            "audio_ok": False,
            "tape_ok": False,
        }

    monkeypatch.setattr(sa, "_live_session", _live)
    reclaim_calls: list[str] = []

    def _reclaim(instance_id, live, *, root, steps):
        reclaim_calls.append(str(live.get("session_id")))
        phase["reclaimed"] = True
        steps.append(
            {"step": "dead_audio_reclaim", "ok": True, "was_session": live.get("session_id")}
        )
        return {"ok": True, "was_session": live.get("session_id")}

    monkeypatch.setattr(sa, "_reclaim_dead_audio_lock", _reclaim)
    monkeypatch.setattr(
        sa, "_ensure_adb", lambda instance_id, root: {"ok": True, "ready": True}
    )
    monkeypatch.setattr(
        sa,
        "_ensure_streamers_foreground",
        lambda instance_id, root=None, probe=None: {
            "ok": True,
            "action": "already_streamers",
            "place": "dump_dead",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": True,
            "place": "guide_rail",
            "player": False,
            "guide": True,
            "texts_head": ["US ABC SECTION"],
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate",
        lambda *a, **k: {"needs_recover": False, "frozen_now": False},
    )
    opened: list[str] = []

    def _open(*a, **k):
        opened.append("open")
        return {
            "ok": True,
            "opened": {
                "ok": True,
                "selected_title": "NY | New York | ABC WABC",
                "local_network": "ABC",
            },
            "place": "player",
        }

    monkeypatch.setattr(sa, "_retune_want", _open)
    monkeypatch.setattr(
        sa,
        "_prove_want",
        lambda *a, **k: {
            "ok": True,
            "why": "local_title",
            "identity": {"selected_title": "NY | New York | ABC WABC"},
        },
    )
    monkeypatch.setattr(
        sa,
        "ensure_fullscreen",
        lambda *a, **k: {"ok": True, "place": "player"},
    )
    monkeypatch.setattr(
        sa,
        "_stamp_cutover",
        lambda *a, **k: {"ok": True},
    )
    started: list[str] = []

    def _start(**k):
        started.append(str(k.get("channel_id")))
        phase["taping"] = True
        return {"ok": True, "pid": 1}

    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record", _start
    )
    out = sa.reconcile_seat("Nougat32_1", root=data_root, want_record=True)
    assert reclaim_calls == ["sess_dead"]
    assert opened == ["open"]
    assert out["action"] == "retuned"
    assert out["ok"] is True
    assert started == ["ABC_LOCAL_FLAGSHIP"]


def test_freeze_needs_recover_restarts_instead_of_hold(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aged freeze on stamped take must call restart_frozen_take, not hold."""
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel
    from tools.windows_lab import seat_agent as sa

    monkeypatch.setattr(sa.time, "sleep", lambda *_a, **_k: None)
    stamp_verified_channel(
        "Nougat32",
        "CBS_LOCAL_FLAGSHIP",
        root=data_root,
        via="test",
        session_id="sess_frozen",
        require_identity=False,
    )
    monkeypatch.setattr(
        sa,
        "board_want",
        lambda instance_id, root=None: {
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "want": "CBS_LOCAL_FLAGSHIP",
            "named": True,
            "assignment": {},
        },
    )
    monkeypatch.setattr(
        sa,
        "_live_session",
        lambda instance_id, root: {
            "lock": {"session_id": "sess_frozen", "holder_pid": 1},
            "session_id": "sess_frozen",
            "recording": True,
            "audio_ok": True,
            "tape_ok": True,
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
            "place": "dump_dead",
        },
    )
    monkeypatch.setattr(
        sa,
        "_probe_ui",
        lambda instance_id, root: {
            "ok": False,
            "place": "dump_dead",
            "player": False,
            "guide": False,
        },
    )
    monkeypatch.setattr(
        sa,
        "_on_want",
        lambda instance_id, want, session_id, root=None: True,
    )
    monkeypatch.setattr(
        "tools.windows_lab.desk_freeze.run_desk_freeze_gate",
        lambda *a, **k: {
            "frozen_now": True,
            "needs_recover": True,
            "freeze_age_s": 120.0,
            "stuck_reason": "picture_frozen",
        },
    )
    calls: list[dict] = []

    def _restart(*a, **k):
        calls.append(dict(k))
        return {"ok": True, "why": "picture_frozen"}

    monkeypatch.setattr(
        "tools.windows_lab.desk_orchestrator.restart_frozen_take", _restart
    )
    opened: list[str] = []
    monkeypatch.setattr(
        sa,
        "_retune_want",
        lambda *a, **k: opened.append("open") or {"ok": False},
    )
    out = sa.reconcile_seat("Nougat32", root=data_root, want_record=True)
    assert out["action"] == "freeze_restarted"
    assert out["ok"] is True
    assert opened == []
    assert calls and calls[0].get("channel_id") == "CBS_LOCAL_FLAGSHIP"
