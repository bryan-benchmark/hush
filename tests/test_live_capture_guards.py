"""TNF-night class guards: requeue, page events, hold lift, in-window failed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.windows_lab.live_capture_guards import (
    GUIDE_OPEN_MAX_ATTEMPTS,
    handle_guide_open_failure,
    job_in_capture_window,
    tnf_schedule_owns_instance,
)
from tools.windows_lab.notify import ALERT_EVENTS, alert_event_for_job


def test_alert_events_include_tnf_night_pages() -> None:
    for ev in (
        "guide_open_failed",
        "sports_guide_stale",
        "audit_live_window_failed",
        "booking_no_tape",
        "dump_circuit_live_sports",
        "tnf_hold_lifted_after_fail",
        "record_off_live_sports",
        "prove_open_failed",
        "sports_shortcut_stale",
        "booking_pair_broken",
        "booking_wrong_channel",
        "streamers_blocked_overlay",
        "adb_hang_classified",
        "guide_open_failed_unattributed",
    ):
        assert ev in ALERT_EVENTS


def test_booking_tape_grace_skips_fresh_lock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from tools.windows_lab.live_capture_guards import check_booking_tape

    sent: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda event, **k: sent.append(event) or {"ok": True, "event": event},
    )
    monkeypatch.setattr("tools.windows_lab.live_capture_guards._emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.recording_schedule.publish_recording_schedule",
        lambda root=None, rebuild_plan=False: {
            "active_booking": {"id": "cfb_sat"},
            "override_active": False,
            "assignments": [
                {"instance_id": "Nougat32", "channel_id": "ESPN_US", "booking_id": "cfb_sat"},
            ],
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {
            "session_id": "streamers_20261122T000311Z_CFB_SAT_C_Nougat32",
            "acquired_utc": datetime.now(timezone.utc).isoformat(),
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._session_still_age_s",
        lambda sid, root=None: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True, exist_ok=True)
    out = check_booking_tape(root=tmp_path)
    assert out["ok"] is True
    assert out["warming"]
    assert "booking_no_tape" not in sent


def test_booking_identity_sports_card_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import check_booking_identity

    sent: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda event, **k: sent.append(event) or {"ok": True, "event": event},
    )
    monkeypatch.setattr("tools.windows_lab.live_capture_guards._emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.recording_schedule.publish_recording_schedule",
        lambda root=None, rebuild_plan=False: {
            "active_booking": {"id": "cfb_sat"},
            "override_active": False,
            "assignments": [
                {"instance_id": "Nougat32", "channel_id": "ESPN_US", "booking_id": "cfb_sat"},
                {"instance_id": "Nougat32_1", "channel_id": "ESPN2_US", "booking_id": "cfb_sat"},
            ],
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.stream_status.fleet_rows",
        lambda root=None: [
            {
                "instance_id": "Nougat32",
                "program_title": "CBS NEWS NEW YORK SATURDAY COLLEGE FOOTBALL : ARKANSAS AT TEXAS",
            },
            {
                "instance_id": "Nougat32_1",
                "program_title": "US: FOX NEWS COLLEGE FOOTBALL : NORTHERN ILLINOIS AT NORTH DAKOTA STATE",
            },
        ],
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {
            "session_id": "streamers_old_ESPN_US_Nougat32",
            "acquired_utc": "2026-11-21T20:00:00+00:00",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True, exist_ok=True)
    out = check_booking_identity(root=tmp_path, grace_s=0)
    assert out["ok"] is True
    assert "booking_wrong_channel" not in sent


def test_page_dump_skips_notify_while_capturing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tools.windows_lab.live_capture_guards import page_dump_circuit_live_sports

    sent: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda event, **k: sent.append(event) or {"ok": True, "event": event},
    )
    monkeypatch.setattr("tools.windows_lab.live_capture_guards._emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.instance_capture_live",
        lambda iid, root=None: True,
    )
    out = page_dump_circuit_live_sports(instance_id="Nougat32_1", root=tmp_path)
    assert out and out.get("skipped") is True
    assert not sent


def test_on_correct_channel_sports_ticker_noise() -> None:
    from tools.windows_lab.recording_schedule import _on_correct_channel

    # Local ticker alone + sports card does NOT certify ESPN (need ESPN chrome).
    assert not _on_correct_channel(
        {
            "ui_kind": "player_fullscreen",
            "local_calls": "WCBS",
            "local_network": "CBS",
            "program_title": "COLLEGE FOOTBALL : ARKANSAS AT TEXAS",
            "intended_hold_channel_id": "ESPN_US",
        },
        {"channel_id": "ESPN_US", "nav_route": "ESPN_US", "hold_if_on_air": True},
    )
    # Blank hold + generic game key must NOT self-certify ESPN (other net).
    assert not _on_correct_channel(
        {
            "ui_kind": "player_chrome",
            "local_calls": "WANF",
            "local_network": "CBS",
            "program_key": "pittsburgh steelers at cincinnati bengals",
            "intended_hold_channel_id": None,
            "last_reason": "intended_channel_hold_no_local",
        },
        {"channel_id": "ESPN_US", "nav_route": "ESPN_US", "hold_if_on_air": True},
    )
    # ESPN-named chrome + sports card may hold without stamp.
    assert _on_correct_channel(
        {
            "ui_kind": "player_chrome",
            "selected_title": "ESPN College Football",
            "program_key": "arkansas at texas",
            "intended_hold_channel_id": None,
        },
        {"channel_id": "ESPN_US", "nav_route": "ESPN_US", "hold_if_on_air": True},
    )


def test_board_missing_player_holds_not_retune() -> None:
    from tools.windows_lab.recording_schedule import board_channel_decision

    # Not recording + missing player → must open (booking start).
    missing = board_channel_decision(
        None,
        {"channel_id": "ESPN_US", "nav_route": "ESPN_US"},
        recording=False,
    )
    assert missing["action"] == "retune"
    assert missing["on_correct_channel"] is False
    assert missing["touch_channel"] is True

    # Recording + missing identity → still not correct (identity = truth).
    live = board_channel_decision(
        None,
        {"channel_id": "ESPN_US", "nav_route": "ESPN_US"},
        recording=True,
    )
    assert live["on_correct_channel"] is False
    assert live["touch_channel"] is True

    soft_while_live = board_channel_decision(
        {
            "ui_kind": "player_fullscreen",
            "last_reason": "duplicate_stream:same_program:college football",
            "intended_hold_channel_id": "ESPN2_US",
            "selected_title": "US: ESPN 2",
            "session_id": "streamers_ESPN2_US_Nougat32_x",
        },
        {"channel_id": "ESPN2_US", "nav_route": "ESPN2_US"},
        recording=True,
        session_id="streamers_ESPN2_US_Nougat32_x",
    )
    assert soft_while_live["action"] == "hold"
    assert soft_while_live["on_correct_channel"] is True
    assert soft_while_live["touch_channel"] is False


def test_board_recording_wrong_local_retunes() -> None:
    from tools.windows_lab.recording_schedule import board_channel_decision

    # Tape running on FOX while board wants ABC → retune (recording ≠ correct).
    wrong = board_channel_decision(
        {
            "ui_kind": "player_chrome",
            "local_network": "FOX",
            "local_calls": "WAGA",
            "program_key": "los angeles chargers at baltimore ravens",
            "intended_hold_channel_id": "ESPN_US",
            "last_reason": "intended_channel_hold_no_local",
        },
        {
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "any_us_local": True,
            "local": {"network": "ABC", "market": "Los Angeles"},
            "hold_if_on_air": True,
        },
        recording=True,
    )
    assert wrong["on_correct_channel"] is False
    assert wrong["action"] == "open"
    assert wrong["touch_channel"] is True


def test_board_recording_dump_blind_holds() -> None:
    """INCORRECT thrash was retune forever into empty dumps while filler lived."""
    from tools.windows_lab.recording_schedule import board_channel_decision

    blind = board_channel_decision(
        {"ui_kind": "dump_dead", "last_reason": "empty_hierarchy"},
        {
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "any_us_local": True,
            "local": {"network": "ABC"},
        },
        recording=True,
        dump_blocked=True,
    )
    assert blind["on_correct_channel"] is False
    assert blind["action"] == "hold"
    assert blind["touch_channel"] is False
    assert blind["why"] in {
        "recording_dump_blind_hold",
        "wrong_identity_dump_blind",
    }


def test_booking_pair_broken_pages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import check_booking_tape

    sent: list[str] = []

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda event, **k: sent.append(event) or {"ok": True, "event": event},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.recording_schedule.publish_recording_schedule",
        lambda root=None, rebuild_plan=False: {
            "active_booking": {"id": "thu_tnf"},
            "override_active": False,
            "assignments": [
                {"instance_id": "Nougat32", "channel_id": "TNF_PRIME", "booking_id": "thu_tnf"},
                {"instance_id": "Nougat32_1", "channel_id": "CNN_US", "booking_id": "thu_tnf"},
            ],
        },
    )

    def fake_lock(kind, iid, root=None):
        if iid == "Nougat32":
            return {"session_id": "streamers_ok_Nougat32"}
        return None

    monkeypatch.setattr("tools.windows_lab.locks.get_lock", fake_lock)
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._session_still_age_s",
        lambda sid, root=None: 10.0 if "ok" in sid else None,
    )
    # ensure_data_layout → tmp
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True, exist_ok=True)
    out = check_booking_tape(root=tmp_path)
    assert out["pair"]["broken"] is True
    assert "booking_pair_broken" in sent
    # no_lock is soft start-lag — must not page booking_no_tape.
    assert "booking_no_tape" not in sent
    assert any(i.get("why") == "no_lock" for i in out.get("issues") or [])


def test_channel_tokens_tnf() -> None:
    from tools.windows_lab.live_capture_guards import _channel_tokens

    toks = _channel_tokens("TNF_PRIME")
    assert "TNF" in toks or "NFL" in toks
    assert "FOOTBALL" in toks or "PRIME" in toks


def test_ensure_dump_ready_blocks_when_open(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import ensure_dump_ready_for_open
    import tools.windows_lab.fleet_pipeline as fp

    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.refuse_mutate",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.fleet_clash.refuse_if_live_capture",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.get_instance",
        lambda iid, root=None: {"id": iid},
    )
    monkeypatch.setattr(
        "tools.windows_lab.ui_dump.circuit_is_open",
        lambda inst, root=None: True,
    )
    monkeypatch.setattr(
        "tools.windows_lab.ui_dump.get_circuit",
        lambda inst, root=None: {"circuit": "open", "streak": 9, "last_reason": "timeout"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.ui_dump.heal_adb_for_dump",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr(
        fp,
        "_ensure_nav_ready",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    hang = {
        "attributed": True,
        "class": "host_ram_starved",
        "why": "avail_gb=0.1",
        "open_id": "open_test",
        "instance_id": "Nougat32",
    }
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.build_hang_receipt",
        lambda *a, **k: hang,
    )
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.page_hang_class",
        lambda *a, **k: {"ok": True, "event": "adb_hang_classified"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.new_open_id",
        lambda: "open_test",
    )
    out = ensure_dump_ready_for_open("Nougat32", root=tmp_path, max_heals=1)
    assert out["ready"] is False
    assert out["error"] == "dump_circuit_open"
    assert out["open_id"] == "open_test"
    assert out["hang_receipt"]["class"] == "host_ram_starved"


def test_terminal_fail_starts_on_air(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []

    def fake_on_air(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "detached": True, "pid": 1}

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda *a, **k: {"ok": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.off_air_gate.probe_instance_off_air",
        lambda *a, **k: {"off_air": False, "why": "unit"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_resources.memory_snapshot",
        lambda: {
            "ok": True,
            "avail_gb": 8.0,
            "allow_record": True,
            "total_gb": 31.0,
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record",
        fake_on_air,
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "t_onair",
        "label": "TNF test",
        "channel_id": "TNF_PRIME",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(minutes=10)).isoformat(),
        "minutes": 270,
        "guide_open_attempts": GUIDE_OPEN_MAX_ATTEMPTS - 1,
        "guide_open": {"query": "Colts", "error": "event_card_not_playable:remind_record"},
    }
    out = handle_guide_open_failure(
        job,
        err="event_card_not_playable:remind_record",
        guide_open=job["guide_open"],
        root=tmp_path,
    )
    assert out["terminal"] is True
    assert out["next_action"] == "on_air"
    assert calls and calls[0]["channel_id"] == "ON_AIR_CONTINUE"


def test_unbake_future_tnf_guides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import unbake_future_tnf_guides

    now = datetime.now(timezone.utc)
    jobs = {
        "jobs": [
            {
                "job_id": "far",
                "channel_id": "TNF_PRIME",
                "status": "scheduled",
                "start_utc": (now + timedelta(days=7)).isoformat(),
                "guide": {"search_query": "Colts", "channel_title": "Colts at Texans"},
            },
            {
                "job_id": "soon",
                "channel_id": "TNF_PRIME",
                "status": "scheduled",
                "start_utc": (now + timedelta(hours=12)).isoformat(),
                "guide": {"search_query": "Colts", "channel_title": "Colts at Texans"},
            },
        ]
    }

    monkeypatch.setattr(
        "tools.windows_lab.scheduler.load_jobs",
        lambda root=None: jobs,
    )
    saved = {}

    def fake_save(data, root=None):
        saved["data"] = data

    monkeypatch.setattr("tools.windows_lab.scheduler.save_jobs", fake_save)
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    out = unbake_future_tnf_guides(root=tmp_path)
    assert out["ok"] is True
    assert len(out["cleared"]) == 1
    assert out["cleared"][0]["job_id"] == "far"
    far = next(j for j in jobs["jobs"] if j["job_id"] == "far")
    assert far["guide"]["search_query"] == "NFL"
    soon = next(j for j in jobs["jobs"] if j["job_id"] == "soon")
    assert soon["guide"]["search_query"] == "Colts"


def test_alert_event_for_failed_in_window_pages() -> None:
    start = datetime.now(timezone.utc) - timedelta(minutes=30)
    job = {
        "job_id": "t1",
        "verdict": "live_window_failed",
        "status": "failed",
        "start_utc": start.isoformat(),
        "minutes": 270,
        "issues": ["no ranked channel title in search results"],
        "verdict_streak": 1,
    }
    assert alert_event_for_job(job) in {"guide_open_failed", "audit_live_window_failed"}
    job["verdict"] = "failed"
    job["issues"] = ["no ranked channel title in search results", "failed_inside_capture_window"]
    # job_in_capture_window uses start_utc/minutes on the row
    assert alert_event_for_job(job) == "guide_open_failed"
    # Outside take window → quiet (no forever pages after the game).
    job["start_utc"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    job["verdict"] = "live_window_failed"
    assert alert_event_for_job(job) is None


def test_alert_event_suppresses_start_claim_and_overdue_busy() -> None:
    start = datetime.now(timezone.utc) - timedelta(minutes=30)
    claim = {
        "job_id": "claim1",
        "verdict": "live_window_failed",
        "status": "failed",
        "start_utc": start.isoformat(),
        "minutes": 270,
        "issues": [
            "detached session did not claim lock (still starting_ or exited)",
            "failed_inside_capture_window",
        ],
        "verdict_streak": 5,
    }
    assert alert_event_for_job(claim) is None
    overdue = {
        "job_id": "ov1",
        "verdict": "overdue",
        "status": "scheduled",
        "start_utc": start.isoformat(),
        "minutes": 30,
        "issues": [
            "resource busy: streamers_20261125T_ON_AIR_CONTINUE_Nougat32",
            "start time passed but status still scheduled (run-due blocked or task down)",
        ],
        "verdict_streak": 9,
    }
    assert alert_event_for_job(overdue) is None


def test_handle_start_claim_failure_requeues_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tools.windows_lab.live_capture_guards import handle_start_claim_failure

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.release_job_starting_lock",
        lambda job, root=None: {"ok": True, "released": f"starting_{job['job_id']}"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.start_on_air_after_terminal_fail",
        lambda *a, **k: {"ok": False},
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "sc1",
        "channel_id": "ABC_LOCAL_FLAGSHIP",
        "instance_id": "Nougat32",
        "status": "running",
        "start_utc": (now - timedelta(minutes=5)).isoformat(),
        "minutes": 30,
        "guide_open_attempts": 0,
    }
    out = handle_start_claim_failure(
        job,
        err="detached session did not claim lock (still starting_ or exited)",
        root=tmp_path,
    )
    assert out["terminal"] is False
    assert out["next_action"] == "requeue"
    assert job["status"] == "scheduled"
    assert int(job["guide_open_attempts"]) == 1
    out2 = handle_start_claim_failure(
        job,
        err="detached session did not claim lock (still starting_ or exited)",
        root=tmp_path,
    )
    assert out2["terminal"] is True
    assert job["status"] == "failed"


def test_reconcile_parent_requeues_completed_dump_fail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tools.windows_lab.live_capture_guards import reconcile_owed_parent_windows

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: None,
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "cnn_owed",
        "label": "Fri ROI afternoon CNN",
        "status": "completed",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(hours=1)).isoformat(),
        "minutes": 300,
        "last_error": "dump_circuit_open",
        "closed_reason": "auto_remediate_complete",
        "guide_open_attempts": 2,
    }
    data = {"jobs": [job]}
    actions = reconcile_owed_parent_windows(data, root=tmp_path, now=now)
    assert actions and actions[0]["job_id"] == "cnn_owed"
    assert job["status"] == "scheduled"
    assert job["guide_open_attempts"] == 0
    assert job["parent_requeue_count"] == 1
    assert job["requeue_reason"] == "parent_window_owed_child_failed"


def test_reconcile_stuck_running_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tools.windows_lab.live_capture_guards import reconcile_stuck_running_starts

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    released: list[tuple] = []

    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {
            "session_id": "starting_cnn_stuck",
            "job_id": "cnn_stuck",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.release",
        lambda kind, iid, root=None: released.append((kind, iid)),
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "cnn_stuck",
        "label": "Fri ROI afternoon CNN",
        "status": "running",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(hours=1)).isoformat(),
        "started_utc": (now - timedelta(minutes=12)).isoformat(),
        "minutes": 300,
        "last_error": "guide open failed",
        "session_id": None,
    }
    actions = reconcile_stuck_running_starts({"jobs": [job]}, root=tmp_path, now=now)
    assert actions and actions[0]["why"] == "start_timeout"
    assert job["status"] == "scheduled"
    assert job.get("next_attempt_utc")
    assert job.get("requeue_reason") == "start_timeout"
    assert released == [("streamers", "Nougat32")]


def test_reconcile_parent_skips_live_lock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import reconcile_owed_parent_windows

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "streamers_alive", "job_id": "cnn_owed"},
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "cnn_owed",
        "status": "completed",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(hours=1)).isoformat(),
        "minutes": 300,
        "last_error": "dump_circuit_open",
    }
    actions = reconcile_owed_parent_windows({"jobs": [job]}, root=tmp_path, now=now)
    assert actions == []
    assert job["status"] == "completed"


def test_reconcile_parent_stops_dump_flake_after_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Dump-circuit parent requeues must not reset forever once ADB is healthy."""
    from tools.windows_lab.live_capture_guards import reconcile_owed_parent_windows

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.ui_dump.circuit_is_open",
        lambda *a, **k: False,
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "mnf_flake",
        "label": "Monday Night Football",
        "status": "failed",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(hours=1)).isoformat(),
        "minutes": 300,
        "last_error": "dump_circuit_open",
        "parent_requeue_count": 2,
        "guide_open": {"place": "dump_dead", "error": "dump_circuit_open"},
    }
    actions = reconcile_owed_parent_windows({"jobs": [job]}, root=tmp_path, now=now)
    assert actions == []
    assert job["status"] == "failed"


def test_requeue_skips_outside_window() -> None:
    from tools.windows_lab.schedule_audit import requeue_live_window_failed_jobs

    now = datetime.now(timezone.utc)
    dead = {
        "job_id": "old",
        "status": "failed",
        "start_utc": (now - timedelta(days=1)).isoformat(),
        "minutes": 60,
        "guide_open_attempts": 1,
        "label": "old fail",
    }
    live = {
        "job_id": "live",
        "status": "failed",
        "start_utc": (now - timedelta(minutes=20)).isoformat(),
        "minutes": 270,
        "guide_open_attempts": 1,
        "label": "in window",
    }
    data = {"jobs": [dead, live]}
    rows = [
        {"job_id": "old", "verdict": "failed"},
        {"job_id": "live", "verdict": "live_window_failed"},
        {"job_id": "also_failed_label", "verdict": "failed"},
    ]
    actions = requeue_live_window_failed_jobs(data, rows)
    assert [a["job_id"] for a in actions] == ["live"]
    assert live["status"] == "scheduled"
    assert dead["status"] == "failed"


def test_sync_upcoming_sports_clears_espnu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.windows_lab.live_capture_guards import sync_upcoming_sports_guides

    now = datetime.now(timezone.utc)
    jobs = {
        "jobs": [
            {
                "job_id": "cfb1",
                "shortcut_id": "CFB_FRI",
                "channel_id": "CFB_FRI",
                "status": "scheduled",
                "start_utc": (now + timedelta(hours=8)).isoformat(),
                "minutes": 210,
                "label": "Fri CFB",
                "guide": {
                    "search_query": "College Football",
                    "channel_title": "ESPNU",
                    "channel_title_match": "ESPNU",
                },
            }
        ]
    }
    monkeypatch.setattr("tools.windows_lab.scheduler.load_jobs", lambda root=None: jobs)
    saved: dict = {}

    def fake_save(data, root=None):
        saved["data"] = data

    monkeypatch.setattr("tools.windows_lab.scheduler.save_jobs", fake_save)
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.streamers_open.get_shortcut",
        lambda sid, root=None: {
            "kind": "sports",
            "search_query": "College Football",
            "channel_title": "ESPN",
        },
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.job_looks_live_sports",
        lambda job: True,
    )
    out = sync_upcoming_sports_guides(root=tmp_path, horizon_hours=96)
    assert out["ok"] is True
    g = jobs["jobs"][0]["guide"]
    assert g.get("channel_title") in {"", None}
    assert g.get("poison_title_cleared") in {"ESPNU", "ESPN"}
    assert saved.get("data") is jobs


def test_job_in_capture_window() -> None:
    now = datetime.now(timezone.utc)
    job = {
        "start_utc": (now - timedelta(hours=1)).isoformat(),
        "minutes": 270,
    }
    assert job_in_capture_window(job, now=now) is True
    job["start_utc"] = (now - timedelta(days=2)).isoformat()
    assert job_in_capture_window(job, now=now) is False


def test_handle_guide_open_failure_dump_dead_attributes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pages: list[str] = []

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        lambda event, **k: {"ok": True, "event": event},
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    hang = {
        "attributed": True,
        "class": "uiautomator_hang",
        "why": "dump_timeout_while_device",
        "open_id": "open_dead1",
        "instance_id": "Nougat32",
        "dump_reason": "dump_dead",
    }
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.build_hang_receipt",
        lambda *a, **k: hang,
    )
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.page_hang_class",
        lambda receipt, **k: pages.append(receipt.get("class")) or {"ok": True},
    )
    monkeypatch.setattr(
        "tools.windows_lab.instances.get_instance",
        lambda iid, root=None: {"id": iid},
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "dump_attr",
        "label": "P0 news",
        "instance_id": "Nougat32",
        "start_utc": (now - timedelta(minutes=5)).isoformat(),
        "minutes": 60,
        "guide_open": {"place": "dump_dead", "error": "dump_circuit_open", "open_id": "open_dead1"},
    }
    out = handle_guide_open_failure(
        job,
        err="dump_circuit_open",
        guide_open=job["guide_open"],
        root=tmp_path,
    )
    assert pages == ["uiautomator_hang"]
    assert job.get("last_hang_class") == "uiautomator_hang"
    assert job.get("last_open_id") == "open_dead1"
    assert out["terminal"] is False


def test_handle_guide_open_failure_requeues(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[tuple[str, str]] = []

    def fake_notify(event: str, *, detail: str = "", dedupe_key: str | None = None, root=None, **_k):
        sent.append((event, str(dedupe_key)))
        return {"ok": True, "event": event, "skipped": False}

    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._notify",
        fake_notify,
    )
    monkeypatch.setattr(
        "tools.windows_lab.live_capture_guards._emit",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "tools.windows_lab.off_air_gate.probe_instance_off_air",
        lambda *a, **k: {"off_air": False, "why": "unit"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.farm_loop.start_on_air_record",
        lambda **k: {"ok": True, "detached": True, "pid": 1},
    )
    now = datetime.now(timezone.utc)
    job = {
        "job_id": "fcb_test",
        "label": "TNF test",
        "channel_id": "TNF_PRIME",
        "start_utc": (now - timedelta(minutes=10)).isoformat(),
        "minutes": 270,
        "guide": {"search_query": "Commanders"},
        "guide_open": {"query": "Colts", "error": "no ranked channel title in search results"},
        "status": "running",
    }
    out = handle_guide_open_failure(
        job,
        err="no ranked channel title in search results",
        guide_open=job["guide_open"],
        root=tmp_path,
    )
    assert out["terminal"] is False
    assert out["next_action"] == "requeue"
    assert job["status"] == "scheduled"
    assert job["guide_open_attempts"] == 1
    assert sent and sent[0][0] == "guide_open_failed"

    # Exhaust attempts → terminal
    job["guide_open_attempts"] = GUIDE_OPEN_MAX_ATTEMPTS - 1
    out2 = handle_guide_open_failure(
        job,
        err="no ranked channel title in search results",
        guide_open=job["guide_open"],
        root=tmp_path,
    )
    assert out2["terminal"] is True
    assert job["status"] == "failed"


def test_tnf_hold_lifts_when_job_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)

    monkeypatch.setattr(
        "tools.windows_lab.tnf_thursday.tnf_hold_active",
        lambda now=None: {"active": True, "why": "Thu hold"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.scheduler.list_jobs",
        lambda root=None: [
            {
                "job_id": "dead",
                "channel_id": "TNF_PRIME",
                "status": "failed",
                "start_utc": (now - timedelta(hours=1)).isoformat(),
                "minutes": 270,
            }
        ],
    )
    state = tnf_schedule_owns_instance(now=now)
    assert state["calendar_hold"] is True
    assert state["owns"] is False
