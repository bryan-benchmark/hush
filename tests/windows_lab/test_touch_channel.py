"""Hold-first touch_channel + green/yellow/red player status."""

from __future__ import annotations

from tools.windows_lab.touch_channel import (
    allow_careful_touch,
    evaluate_player_status,
    job_touch_channel,
    stamp_job_touch_fields,
)


def test_default_job_holds() -> None:
    assert job_touch_channel({}) is False
    assert job_touch_channel({"hold_if_on_air": True}) is False
    assert job_touch_channel({"touch_channel": False}) is False
    assert job_touch_channel({"touch_channel": True}) is True
    assert job_touch_channel({"hold_if_on_air": False}) is True


def test_stamp_hold_vs_schedule_retune() -> None:
    hold = stamp_job_touch_fields({}, action="hold")
    assert hold["touch_channel"] is False
    assert hold["hold_if_on_air"] is True
    assert hold["apply_channel"] is False

    retune = stamp_job_touch_fields({"hold_if_on_air": True}, action="retune")
    assert retune["touch_channel"] is True


def test_green_status_hands_off() -> None:
    st = evaluate_player_status(
        assignment={"action": "hold", "on_correct_channel": True, "hold_if_on_air": True},
        lock={"session_id": "streamers_20261121T120000Z_ESPN_US_Nougat32"},
        health={"ok": True, "reason": "identity_on_air_healthy"},
        ui_kind="player",
    )
    assert st["status"] == "green"
    assert st["touch_channel"] is False
    assert st["hands_off"] is True


def test_guide_ui_never_green_even_if_stamp_says_correct() -> None:
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "hold_if_on_air": True,
        },
        lock={"session_id": "streamers_x"},
        health={"ok": True, "reason": "identity_on_air_healthy"},
        ui_kind="section_grid",
    )
    assert st["status"] == "red"
    assert st["why"].startswith("ui_not_player:")
    assert st["on_correct_channel"] is False
    # Section grid is windowed chrome — punch FS, do not full retune.
    assert st["triage_need"] == "fix_fullscreen"
    assert st["touch_channel"] is True
    assert st["hands_off"] is False


def test_bluestacks_home_is_red_retune() -> None:
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "channel_id": "ESPN_US",
            "hold_if_on_air": True,
        },
        lock={"session_id": "streamers_x"},
        health={"ok": True},
        ui_kind="bluestacks_home",
    )
    assert st["status"] == "red"
    assert "bluestacks_home" in st["why"]


def test_yellow_blank_dump_no_touch() -> None:
    st = evaluate_player_status(
        assignment={"action": "hold", "on_correct_channel": True, "hold_if_on_air": True},
        lock={"session_id": "streamers_x"},
        health={"ok": False, "reason": "dump_dead"},
    )
    assert st["status"] == "yellow"
    assert st["touch_channel"] is False


def test_picture_frozen_outranks_dump_dead() -> None:
    from tools.windows_lab.touch_channel import triage_player_issue

    need = triage_player_issue(
        status="red",
        why="picture_frozen",
        on_correct=True,
        recording=True,
        health_ok=False,
        reason="picture_frozen",
        ui_kind="dump_dead",
        schedule_action="hold",
    )
    assert need["need"] == "fix_picture"


def test_schedule_retune_is_red_touch() -> None:
    # Unlocked box may retune; live lock with board unmet stays red (restart path).
    st = evaluate_player_status(
        assignment={
            "action": "retune",
            "on_correct_channel": False,
            "channel_id": "ESPN_US",
            "touch_channel": True,
        },
        lock=None,
        health={"ok": True, "reason": "identity_on_air_healthy"},
        schedule_action="retune",
    )
    assert st["status"] == "red"
    assert st["touch_channel"] is True

    unmet = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": False,
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "touch_channel": False,
            "hold_if_on_air": True,
        },
        lock={"session_id": "streamers_x"},
        health={"ok": True, "reason": "identity_on_air_healthy"},
        schedule_action="hold",
    )
    assert unmet["status"] == "red"
    assert unmet["on_correct_channel"] is False
    assert unmet["triage_need"] == "fix_channel"
    assert unmet["touch_channel"] is True


def test_proven_break_allows_careful_touch() -> None:
    # Explicit no-touch is absolute; without it, proven break may force touch.
    blocked = allow_careful_touch(
        job={"hold_if_on_air": True, "touch_channel": False},
        reason="wrong_local",
        force=True,
        status="red",
    )
    assert blocked["touch"] is False

    gate = allow_careful_touch(
        job={"hold_if_on_air": True},
        reason="wrong_local",
        force=True,
        status="red",
    )
    assert gate["touch"] is True

    hold = allow_careful_touch(
        job={"hold_if_on_air": True},
        reason="dump_dead",
        force=True,
        status="yellow",
    )
    assert hold["touch"] is False


def test_open_guide_skips_when_no_touch(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import scheduler

    out = scheduler._open_guide_before_record(
        {
            "instance_id": "Nougat32",
            "channel_id": "ESPN_US",
            "nav_route": "ESPN_US",
            "open_via": "nav",
            "hold_if_on_air": True,
            "touch_channel": False,
        },
        root=tmp_path,
    )
    assert out.get("ok") is True
    assert out.get("skipped") is True
    assert out.get("reason") == "no_touch_channel"


def test_triage_not_green_picks_fix() -> None:
    from tools.windows_lab.touch_channel import triage_player_issue

    # Soft guide_stuck while recording → wait (do not yank FS).
    soft_fs = triage_player_issue(
        status="yellow",
        why="guide_stuck",
        on_correct=True,
        recording=True,
        health_ok=False,
        reason="guide_stuck",
        ui_kind="guide_like",
    )
    assert soft_fs["need"] == "wait_observe"
    assert soft_fs["touch"] is False

    # Real guide surface when not capturing → fix_fullscreen.
    fs = triage_player_issue(
        status="red",
        why="not_fullscreen",
        on_correct=True,
        recording=False,
        health_ok=False,
        reason="not_fullscreen",
        ui_kind="guide",
    )
    assert fs["need"] == "fix_fullscreen"
    assert fs["touch"] is True

    ch = triage_player_issue(
        status="red",
        why="schedule_retune",
        on_correct=False,
        recording=False,
        health_ok=False,
        schedule_action="retune",
    )
    assert ch["need"] == "fix_channel"

    pic = triage_player_issue(
        status="red",
        why="error_ui",
        on_correct=True,
        recording=True,
        health_ok=False,
        reason="error_ui",
    )
    assert pic["need"] == "fix_picture"

    wait = triage_player_issue(
        status="yellow",
        why="dump_dead",
        on_correct=True,
        recording=True,
        health_ok=False,
        reason="dump_dead",
    )
    assert wait["need"] == "wait_observe"
    assert wait["touch"] is False


def test_soft_guide_like_while_recording_is_wait() -> None:
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "hold_if_on_air": True,
            "touch_channel": False,
        },
        lock={"session_id": "streamers_cfb_x"},
        health={"ok": False, "reason": "guide_stuck:guide_like:90s"},
        ui_kind="guide_like",
    )
    assert st["status"] == "yellow"
    assert st["triage_need"] == "wait_observe"
    assert st["touch_channel"] is False


def test_tiny_preview_while_recording_punches_fullscreen() -> None:
    """Wheel/Jeopardy letterbox must not soft-hold under a live take."""
    from tools.windows_lab.touch_channel import triage_player_issue

    st = triage_player_issue(
        status="yellow",
        why="not_fullscreen",
        on_correct=True,
        recording=True,
        health_ok=True,
        reason="not_fullscreen",
        ui_kind="tiny_preview",
    )
    assert st["need"] == "fix_fullscreen"
    assert st["touch"] is True

    chrome = triage_player_issue(
        status="yellow",
        why="player_chrome",
        on_correct=True,
        recording=True,
        health_ok=True,
        reason="",
        ui_kind="player_chrome",
    )
    assert chrome["need"] == "fix_fullscreen"
    assert chrome["touch"] is True

def test_evaluate_includes_triage() -> None:
    st = evaluate_player_status(
        assignment={"action": "hold", "on_correct_channel": True},
        lock={"session_id": "streamers_x"},
        health={"ok": False, "reason": "error_ui"},
        ui_kind="player_fullscreen",
    )
    assert st["status"] == "red"
    assert st["triage_need"] == "fix_picture"


def test_reason_aliases_map_probe_vocab() -> None:
    st = evaluate_player_status(
        assignment={"action": "hold", "on_correct_channel": True, "hold_if_on_air": True},
        lock={"session_id": "streamers_x"},
        health={"ok": False, "reason": "picture_blue_spinner"},
        ui_kind="player_fullscreen",
    )
    assert st["heartbeat_reason"] == "spinner_stuck"
    assert st["status"] == "red"
    assert st["triage_need"] == "fix_picture"


def test_hold_gate_ceilings_triage_touch() -> None:
    # Explicit no-touch + unproven reason → wait, never touch.
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "hold_if_on_air": True,
            "touch_channel": False,
        },
        lock={"session_id": "streamers_x"},
        health={"ok": False, "reason": "dump_dead"},
    )
    assert st["touch_channel"] is False
    assert st["triage_need"] == "wait_observe"


def test_adb_gate_booth_and_hold(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import adb_gate

    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.booth_held", lambda root=None: True
    )
    assert adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="heal_back")
    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.booth_held", lambda root=None: False
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda iid, root=None: {
            "action": "hold",
            "hold_if_on_air": True,
            "player_status": "green",
            "hands_off": True,
        },
    )
    assert adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="heal_back")
    assert adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="launch_app")
    assert (
        adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="connect_only") is None
    )


def test_adb_gate_allows_heal_on_retune_without_tape(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import adb_gate

    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.booth_held", lambda root=None: False
    )
    monkeypatch.setattr(
        adb_gate, "instance_capture_live", lambda iid, root=None: False
    )
    monkeypatch.setattr(
        "tools.windows_lab.touch_channel.load_assignment_for_instance",
        lambda iid, root=None: {
            "action": "retune",
            "schedule_action": "retune",
            "hold_if_on_air": True,
            "player_status": "yellow",
            "hands_off": True,
        },
    )
    assert adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="heal_back") is None


def test_classify_outcome_helpers() -> None:
    from tools.windows_lab.triage_command import _classify_outcome

    assert (
        _classify_outcome(
            "wait_observe",
            {"status": "yellow", "health_ok": False},
            {"status": "yellow", "health_ok": False},
            {"skipped": True, "ok": True},
        )
        == "held"
    )
    assert (
        _classify_outcome(
            "fix_picture",
            {"status": "red", "health_ok": False},
            {"status": "green", "health_ok": True, "triage_need": "none"},
            {"ok": True},
        )
        == "fixed"
    )
    assert (
        _classify_outcome(
            "fix_channel",
            {"status": "green", "health_ok": True},
            {"status": "red", "health_ok": False},
            {"ok": False},
        )
        == "broke"
    )


def test_explicit_no_touch_absolute_even_with_force() -> None:
    from tools.windows_lab.touch_channel import allow_careful_touch

    gate = allow_careful_touch(
        job={"touch_channel": False, "hold_if_on_air": True},
        reason="picture_frozen",
        force=True,
        status="red",
    )
    assert gate["touch"] is False
    assert gate["why"] == "explicit_no_touch"


def test_unknown_reason_stays_yellow_while_recording() -> None:
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "hold_if_on_air": True,
            "touch_channel": False,
        },
        lock={"session_id": "streamers_x"},
        health={"ok": False, "reason": "not_healthy_for_on-air_record"},
    )
    assert st["status"] == "yellow"
    assert st["touch_channel"] is False


def test_soft_duplicate_news_is_not_proven_wrong_pack() -> None:
    from tools.windows_lab.touch_channel import _reason_token, evaluate_player_status

    assert _reason_token("duplicate_stream:same_calls:NEWS@Nougat32_1") == "identity_blank"
    st = evaluate_player_status(
        assignment={
            "action": "hold",
            "on_correct_channel": True,
            "hold_if_on_air": True,
            "touch_channel": False,
        },
        lock={"session_id": "streamers_x_ESPN2"},
        health={"ok": False, "reason": "duplicate_stream:same_calls:NEWS@Nougat32"},
    )
    assert st["status"] == "yellow"
    assert st["triage_need"] == "wait_observe"
    assert st["touch_channel"] is False


def test_recording_fullscreen_board_retune_fixes_channel() -> None:
    from tools.windows_lab.touch_channel import triage_player_issue

    t = triage_player_issue(
        status="red",
        why="schedule_retune",
        on_correct=False,
        recording=True,
        health_ok=True,
        reason="schedule_retune",
        ui_kind="player_fullscreen",
        schedule_action="retune",
    )
    assert t["need"] == "fix_channel"
    assert t["touch"] is True

    # Soft duplicate while already on intent still waits.
    soft = triage_player_issue(
        status="yellow",
        why="recording_holds_schedule_retune",
        on_correct=True,
        recording=True,
        health_ok=False,
        reason="duplicate_stream",
        ui_kind="player_fullscreen",
        schedule_action="retune",
    )
    assert soft["need"] == "wait_observe"
    assert soft["touch"] is False


def test_fix_channel_skips_while_capture_live(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import triage_command

    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": "streamers_x_ESPN2_US_Nougat32_1"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.refuse_mutate",
        lambda *a, **k: "capture_lock:reopen_channel",
    )
    out = triage_command._fix_channel(
        "Nougat32_1",
        root=tmp_path,
        assignment={"channel_id": "ESPN2_US"},
    )
    assert out.get("skipped") is True


def test_fix_picture_and_fullscreen_skip_while_live(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import triage_command

    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.refuse_mutate",
        lambda *a, **k: "capture_lock:fix_picture",
    )
    pic = triage_command._fix_picture(
        "Nougat32", root=tmp_path, assignment={"channel_id": "ESPN_US"}
    )
    assert pic.get("skipped") is True
    fs = triage_command._fix_fullscreen(
        "Nougat32", root=tmp_path, assignment={"channel_id": "ESPN_US"}
    )
    assert fs.get("skipped") is True


def test_refuse_mutate_blocks_capture_lock_thrash(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import adb_gate

    monkeypatch.setattr(
        "tools.windows_lab.capture_pause.booth_held", lambda root=None: False
    )
    monkeypatch.setattr(
        adb_gate,
        "instance_capture_live",
        lambda iid, root=None: iid == "Nougat32_1",
    )
    assert adb_gate.refuse_mutate("Nougat32_1", root=tmp_path, op="nav_ready")
    assert adb_gate.refuse_mutate("Nougat32_1", root=tmp_path, op="windows_relaunch")
    assert adb_gate.refuse_mutate("Nougat32_1", root=tmp_path, op="launch_app")
    # Letterbox fix must still run while the take owns the box.
    assert adb_gate.refuse_mutate("Nougat32_1", root=tmp_path, op="fix_fullscreen") is None
    assert adb_gate.refuse_mutate("Nougat32", root=tmp_path, op="nav_ready") is None


def test_launch_bluestacks_skips_launch_app_when_running(monkeypatch) -> None:
    from tools.windows_lab import instances

    monkeypatch.setattr(
        instances,
        "list_running_engines",
        lambda: ["Nougat32_1"],
    )
    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.refuse_mutate",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        instances,
        "load_registry",
        lambda: {"bluestacks_player": str(instances.DEFAULT_BLUESTACKS_PLAYER)},
    )
    # Avoid FileNotFoundError if player path missing on CI — stub is_file.
    class _P:
        def is_file(self):
            return True

        @property
        def parent(self):
            return self

        def __str__(self):
            return "HD-Player.exe"

    monkeypatch.setattr(instances, "DEFAULT_BLUESTACKS_PLAYER", _P())
    monkeypatch.setattr(
        instances,
        "Path",
        lambda p: _P() if "HD-Player" in str(p) or str(p).endswith(".exe") else __import__("pathlib").Path(p),
    )
    out = instances.launch_bluestacks(
        {"id": "Nougat32_1", "engine": "Nougat32_1"},
        launch_app=True,
    )
    assert out.get("skipped") is True
    assert out.get("reason") == "already_running_no_launch_app"


def test_ensure_nav_ready_skips_on_live_capture(monkeypatch, tmp_path) -> None:
    from tools.windows_lab import fleet_pipeline

    monkeypatch.setattr(
        "tools.windows_lab.adb_gate.refuse_mutate",
        lambda *a, **k: "capture_lock:nav_ready",
    )
    out = fleet_pipeline._ensure_nav_ready("Nougat32_1", root=tmp_path)
    assert out.get("skipped") is True
    assert "capture_lock" in str(out.get("reason") or "")
