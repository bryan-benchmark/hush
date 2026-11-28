"""Hold-first channel touch + per-player status for the minute desk tick.

Status (orchestrator every minute):
  green  — board channel matches truth, take is recording, identity ok
           → **do not touch**
  yellow — soft-uncertain (blank dump, weak identity) while board still matches
           → watch only; **no** nav / launch / reopen
  red    — proven break OR board channel unmet (wrong local / schedule retune)
           → one careful retune (stop+open+restart take), not thrash

Tape running never rewrites the board contract. ``hold_no_touch`` only when
intent already matches.
"""

from __future__ import annotations

from typing import Any


# Probe → canonical reason (who's-on-first vocabulary).
REASON_ALIASES = {
    "picture_blue_spinner": "spinner_stuck",
    "blue_spinner": "spinner_stuck",
    "spinner": "spinner_stuck",
    "picture_black_down": "black_screen",
    "black_down": "black_screen",
    "picture_off_air_slate": "error_ui",
    "off_air_slate": "error_ui",
    "frames_frozen": "picture_frozen",
    "blank_frozen": "picture_frozen",
    "freeze": "picture_frozen",
    "hard_fail": "error_ui",
    "player_hard_error": "error_ui",
    "player_decode_error": "error_ui",
    "wrong_channel": "wrong_local",
    "rejected_bad": "wrong_local",
    # Real pack clash is wrong_pack; soft same_calls:NEWS is handled in _reason_token.
    "pluto_or_pack_epg": "wrong_pack",
    # Soft guide-like dumps must NOT become proven not_fullscreen while capturing.
    # Real not_fullscreen is set only from ui_kind, not from stuck timers.
    "empty_event_guide": "guide_like",
}

PROVEN_HOLD_BREAKS = frozenset(
    {
        "error_ui",
        "blocked_overlay",
        "wrong_pack",
        "wrong_local",
        "local_dma",
        "picture_frozen",
        "black_screen",
        "spinner_stuck",
        "not_streamers",
        "app_dead",
        "force_retune",
        "schedule_retune",
        "not_fullscreen",
        "audio_dead",
    }
)

# Soft / unproven — must not authorize nav or launch.
SOFT_UNPROVEN = frozenset(
    {
        "dump_dead",
        "dump_circuit_open",
        "empty_hierarchy",
        "empty_dump",
        "identity_blank",
        "probe_error",
        "ui_blank",
        "guide_like",
        "guide_stuck",
        "menu_frozen",
        "freeze_observed",
        "sports_chrome_soft",
        "unknown",
        "audio_lag",
        "audio_heartbeat_stale",
        "session_picture",
        "soft_dark_loading",
        "",
    }
)


def job_touch_channel(job: dict[str, Any] | None) -> bool:
    """Whether this job may change the channel / relaunch Streamers on start."""
    job = job or {}
    if "touch_channel" in job and job.get("touch_channel") is not None:
        return bool(job.get("touch_channel"))
    if job.get("hold_if_on_air", True):
        return False
    return True


def allow_careful_touch(
    *,
    job: dict[str, Any] | None = None,
    reason: str | None = None,
    force: bool = False,
    status: str | None = None,
) -> dict[str, Any]:
    """Gate for heartbeat/desk reopen. Green never touches."""
    job = job or {}
    st = str(status or "").lower()
    if st == "green":
        return {"ok": True, "touch": False, "why": "status_green"}
    why = str(reason or "").strip().lower()
    explicit = job.get("touch_channel")
    # Explicit no-touch is absolute — soft "proven" reasons used to override
    # and yank FS (schedule_retune / picture_frozen from one bad screencap).
    if explicit is False:
        return {"ok": True, "touch": False, "why": "explicit_no_touch"}
    if explicit is True and st == "red":
        return {"ok": True, "touch": True, "why": "explicit_touch"}
    # Only the allow-list of proven breaks can force touch — unknown reasons
    # used to fall through as hard (inverted allow-list bug).
    # ui_not_player:* = glass is guide/home while board has a named WANT.
    if force and (
        why in PROVEN_HOLD_BREAKS
        or why.startswith("ui_not_player:")
        or why.startswith("schedule_")
    ):
        return {"ok": True, "touch": True, "why": f"proven_break:{why}"}
    if why in SOFT_UNPROVEN or st == "yellow" or (
        why not in PROVEN_HOLD_BREAKS
        and not why.startswith("ui_not_player:")
        and not why.startswith("schedule_")
    ):
        return {"ok": True, "touch": False, "why": "unproven_hold"}
    if job.get("hold_if_on_air", True):
        return {"ok": True, "touch": False, "why": "holding"}
    return {"ok": True, "touch": True, "why": "hold_disabled"}


def stamp_job_touch_fields(
    job: dict[str, Any],
    *,
    hold_if_on_air: bool | None = None,
    touch_channel: bool | None = None,
    action: str | None = None,
) -> dict[str, Any]:
    """Normalize hold/touch on a schedule job or assignment payload."""
    out = dict(job)
    if hold_if_on_air is None:
        hold_if_on_air = bool(out.get("hold_if_on_air", True))
    out["hold_if_on_air"] = bool(hold_if_on_air)
    if touch_channel is None:
        if "touch_channel" in out and out.get("touch_channel") is not None:
            touch_channel = bool(out.get("touch_channel"))
        elif action in {"hold", "capture", "on_air"}:
            touch_channel = False
        elif action in {"retune", "open"} and not hold_if_on_air:
            touch_channel = True
        elif action in {"retune", "open"} and hold_if_on_air:
            # Schedule asked to change — careful touch even under hold-if-on-air.
            touch_channel = True
        else:
            touch_channel = False
    out["touch_channel"] = bool(touch_channel)
    if not out["touch_channel"]:
        out["apply_channel"] = False
    return out


def _reason_token(text: Any) -> str:
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    # heartbeat reasons often look like "error_ui:..." or "picture_frozen:12s"
    head = raw.split(":", 1)[0].strip().replace(" ", "_")
    # Soft: dual CFB OCR both picking "NEWS" from a ticker is NOT two packs.
    # Proven dups are same_number / same_program / same_network only.
    if head == "duplicate_stream":
        rest = raw.split(":", 1)[1] if ":" in raw else ""
        if rest.startswith("same_calls"):
            return "identity_blank"  # soft / unproven — wait_observe
        if rest.startswith("same_number") or rest.startswith("same_program"):
            return "wrong_pack"
        if rest.startswith("same_network"):
            # Two ESPN linears can share "ESPN" network token on sports night — soft.
            if "espn" in rest:
                return "identity_blank"
            return "wrong_pack"
        return "identity_blank"
    return REASON_ALIASES.get(head, head)


# What to do when not green — desk triages before touching.
TRIAGE_FIX_CHANNEL = "fix_channel"
TRIAGE_FIX_FULLSCREEN = "fix_fullscreen"
TRIAGE_FIX_PICTURE = "fix_picture"
TRIAGE_START_RECORD = "start_record"
TRIAGE_WAIT_OBSERVE = "wait_observe"
TRIAGE_NONE = "none"

_GUIDE_OR_MENU = frozenset(
    {
        "guide",
        "guide_like",
        "guide_rail",
        "section_grid",
        "empty_event_guide",
        "search_ui",
        "search_hub",
        "player_chrome",
        "tiny_preview",
    }
)
_PLAYING = frozenset({"player", "player_fullscreen", "player_or_blank"})
_PICTURE_BREAKS = frozenset(
    {
        "error_ui",
        "blocked_overlay",
        "picture_frozen",
        "black_screen",
        "spinner_stuck",
        "not_streamers",
        "app_dead",
    }
)


def triage_player_issue(
    *,
    status: str,
    why: str,
    on_correct: bool,
    recording: bool,
    health_ok: bool,
    reason: str = "",
    ui_kind: str | None = None,
    schedule_action: str | None = None,
) -> dict[str, Any]:
    """When status ≠ green, pick the next careful move (not random heal).

    Order:
      1. schedule retune/open → fix_channel
      2. proven picture break → fix_picture
      3. wrong channel (proven) → fix_channel
      4. on guide/menu / not fullscreen while channel ok → fix_fullscreen
      5. healthy picture, not recording → start_record
      6. yellow / unproven → wait_observe (no ADB channel touch)
    """
    st = str(status or "").lower()
    if st == "green":
        return {
            "need": TRIAGE_NONE,
            "touch": False,
            "detail": "green_hold",
            "priority": 0,
        }

    sched = str(schedule_action or "").lower()
    ui = str(ui_kind or "").lower()
    rc = _reason_token(reason or why)
    fullscreen = ui in {"player", "player_fullscreen", "fullscreen"}

    # Proven picture breaks outrank dump blindness — dump must not hide freeze.
    if rc in _PICTURE_BREAKS:
        return {
            "need": TRIAGE_FIX_PICTURE,
            "touch": True,
            "detail": rc,
            "priority": 2,
        }

    # A moving preview in the guide is not a player. Fullscreen before any
    # "picture is fine, start tape" decision. guide_like while tape is
    # rolling stays a soft OCR hold (handled below).
    soft_ocr_guide = recording and (
        rc in {"guide_stuck", "menu_frozen", "guide_like", "empty_event_guide"}
        or ui in {"guide_like", "empty_event_guide"}
    )
    if not soft_ocr_guide and (ui in _GUIDE_OR_MENU or rc == "not_fullscreen"):
        return {
            "need": TRIAGE_FIX_FULLSCREEN,
            "touch": True,
            "detail": ui or rc or "not_fullscreen",
            "priority": 4,
        }

    # Always-record: starting tape needs no ADB dump. Prefer this over
    # dump_dead_hold so a blind UIAutomator streak cannot leave picture up
    # with want_record=true and no session (orchestrator failure mode).
    if on_correct and health_ok and not recording:
        return {
            "need": TRIAGE_START_RECORD,
            "touch": False,
            "detail": "picture_ok_not_recording",
            "priority": 5,
        }

    # Dump-dead / circuit — hold. Do not punch guide/retune blind (thrash amplifier).
    # Schedule retune used to beat dump; that opened the open_failed loop.
    if ui in {"dump_dead", "dump_circuit_open"} or rc in {
        "dump_dead",
        "device_offline",
        "dump_circuit_open",
        "adb_not_ready",
    }:
        return {
            "need": TRIAGE_WAIT_OBSERVE,
            "touch": False,
            "detail": f"dump_dead_hold:{ui or rc}",
            "priority": 0,
        }

    # Schedule retune/open when dump is healthy and we're not already
    # recording fullscreen — dump must not cancel the plan.
    if (sched in {"retune", "open"} or why.startswith("schedule_")) and not (
        recording and fullscreen
    ):
        return {
            "need": TRIAGE_FIX_CHANNEL,
            "touch": True,
            "detail": why or f"schedule_{sched}",
            "priority": 1,
        }

    # Board contract unmet while recording → fix_channel (desk restarts take).
    # Soft OCR / duplicate noise while already on intent stays observe-only.
    if recording and fullscreen and rc not in _PICTURE_BREAKS and (
        sched in {"retune", "open"} or why.startswith("schedule_")
    ):
        if (not on_correct) or rc in {
            "wrong_local",
            "wrong_pack",
            "local_dma",
            "force_retune",
            "schedule_retune",
        }:
            return {
                "need": TRIAGE_FIX_CHANNEL,
                "touch": True,
                "detail": why or f"schedule_{sched}",
                "priority": 1,
            }
        return {
            "need": TRIAGE_WAIT_OBSERVE,
            "touch": False,
            "detail": "recording_fullscreen_hold",
            "priority": 0,
        }

    if rc in _PICTURE_BREAKS:
        return {
            "need": TRIAGE_FIX_PICTURE,
            "touch": True,
            "detail": rc,
            "priority": 2,
        }

    if (not on_correct) and rc and rc not in SOFT_UNPROVEN:
        return {
            "need": TRIAGE_FIX_CHANNEL,
            "touch": True,
            "detail": rc or "wrong_channel",
            "priority": 3,
        }

    # Soft guide dumps / stuck timers while recording are unproven — sports
    # OCR often looks like a guide rail. Do NOT soft-hold tiny_preview /
    # player_chrome: those are windowed picture (Wheel/Jeopardy letterbox) and
    # must get a fullscreen punch even while tape is rolling.
    soft_guide = rc in {
        "guide_stuck",
        "menu_frozen",
        "guide_like",
        "empty_event_guide",
    } or ui in {"guide_like", "empty_event_guide"}
    if recording and soft_guide:
        return {
            "need": TRIAGE_WAIT_OBSERVE,
            "touch": False,
            "detail": f"soft_guide_hold:{ui or rc}",
            "priority": 6,
        }

    if st == "yellow" or rc in SOFT_UNPROVEN or not rc:
        return {
            "need": TRIAGE_WAIT_OBSERVE,
            "touch": False,
            "detail": rc or why or "unproven",
            "priority": 6,
        }

    # Red but unclassified — prefer fullscreen punch over full retune.
    if on_correct:
        return {
            "need": TRIAGE_FIX_FULLSCREEN,
            "touch": True,
            "detail": rc or why or "red_on_correct",
            "priority": 4,
        }
    return {
        "need": TRIAGE_FIX_CHANNEL,
        "touch": True,
        "detail": rc or why or "red_wrong_channel",
        "priority": 3,
    }


def evaluate_player_status(
    *,
    assignment: dict[str, Any] | None = None,
    lock: dict[str, Any] | None = None,
    health: dict[str, Any] | None = None,
    heartbeat_reason: str | None = None,
    schedule_action: str | None = None,
    ui_kind: str | None = None,
) -> dict[str, Any]:
    """Minute-tick status: green / yellow / red + triage when not green.

    green  → hands off until schedule retunes
    yellow → wait_observe (no nav) until evidence clears
    red    → triage → fix_fullscreen | fix_channel | fix_picture
    """
    assignment = assignment or {}
    lock = lock or {}
    health = health or {}

    sched_action = str(
        schedule_action
        or assignment.get("action")
        or ""
    ).lower()
    board_cid = str(assignment.get("channel_id") or "").strip().upper()
    no_contract = board_cid in {"", "ON_AIR", "ON_AIR_CONTINUE"} or bool(
        assignment.get("no_board_contract")
    )
    # Trust the board stamp — never force on_correct just because action=hold
    # or a take is running (that labeled ABC while FOX stayed on screen).
    on_correct = True if no_contract else bool(assignment.get("on_correct_channel"))
    reason_early = _reason_token(
        heartbeat_reason
        or health.get("reason")
        or (health.get("probe") or {}).get("reason")
        or (health.get("receipt") or {}).get("reason")
    )
    if reason_early in {"wrong_local", "wrong_pack", "local_dma"}:
        on_correct = False
        no_contract = False
    if (
        not no_contract
        and not on_correct
        and sched_action in {"hold", "capture", "on_air", ""}
    ):
        sched_action = "retune"
    if no_contract:
        sched_action = "hold"

    sid = str(lock.get("session_id") or "")
    recording = bool(sid) and not sid.startswith("starting_")
    health_ok = bool(health.get("ok"))
    reason = reason_early
    ui = str(
        ui_kind
        or (health.get("probe") or {}).get("ui_kind")
        or (health.get("identity") or {}).get("ui_kind")
        or assignment.get("ui_kind")
        or ""
    )

    hold_job = dict(assignment)
    hold_job.setdefault("hold_if_on_air", True)
    hold_job.setdefault("touch_channel", assignment.get("touch_channel"))
    if not on_correct:
        hold_job["touch_channel"] = True

    # Guide / home / section grid on the glass can never be green — stamp lies.
    _ui = ui.lower().strip()
    _not_player_ui = _ui in {
        "guide",
        "guide_rail",
        "guide_like",
        "section_grid",
        "tiny_preview",
        "bluestacks_home",
        "home",
        "launcher",
        "search",
        "search_ui",
    }

    if no_contract and recording and (health_ok or not reason) and not _not_player_ui:
        status = "green"
        why = "no_board_contract_hold"
    elif _not_player_ui and not no_contract:
        status = "red"
        why = f"ui_not_player:{_ui}"
        on_correct = False
        hold_job["touch_channel"] = True
        if sched_action in {"hold", "capture", "on_air", ""}:
            sched_action = "retune"
    elif not on_correct:
        status = "red"
        why = (
            reason
            if reason in PROVEN_HOLD_BREAKS
            else f"schedule_{sched_action or 'retune'}"
        )
    elif sched_action in {"retune", "open"} and not recording:
        status = "red"
        why = f"schedule_{sched_action}"
    elif on_correct and recording and health_ok and not _not_player_ui:
        # Named locals: dump_dead/unknown is not proof of flagship player —
        # false greens hid WEHT/guide thrash on the schedule card.
        _local_board = "LOCAL" in board_cid or board_cid.endswith("_FLAGSHIP")
        if _local_board and _ui in {
            "dump_dead",
            "dump_circuit_open",
            "unknown",
            "",
        }:
            status = "yellow"
            why = f"local_unproven_ui:{_ui or 'blank'}"
        else:
            # Never green on guide/home even if stamp says correct.
            status = "green"
            why = "correct_recording_healthy"
    elif not recording and not no_contract:
        # No live lock → never green (board cosmetics used to lag reclaim).
        status = "red" if sched_action in {"retune", "open"} else "yellow"
        why = "not_recording"
    elif reason in PROVEN_HOLD_BREAKS:
        # Allow-list only — unknown / soft reasons stay yellow (never red).
        status = "red"
        why = reason or "proven_issue"
    else:
        status = "yellow"
        why = reason or (
            "not_recording" if not recording else "health_soft"
        )

    triage = triage_player_issue(
        status=status,
        why=why,
        on_correct=on_correct,
        recording=recording,
        health_ok=health_ok,
        reason=reason,
        ui_kind=ui,
        schedule_action=sched_action,
    )
    # Hard ceiling: hold/gate AND triage must both allow touch.
    gate = allow_careful_touch(
        job=hold_job,
        reason=why,
        force=status == "red",
        status=status,
    )
    touch = bool(gate.get("touch")) and bool(triage.get("touch"))
    if status == "green" or triage.get("need") in {
        TRIAGE_NONE,
        TRIAGE_WAIT_OBSERVE,
        TRIAGE_START_RECORD,
    }:
        touch = False

    return {
        "ok": True,
        "status": status,
        "color": status,
        "touch_channel": touch,
        "why": why,
        "on_correct_channel": on_correct,
        "recording": recording,
        "health_ok": health_ok,
        "heartbeat_reason": reason or None,
        "schedule_action": sched_action or None,
        "ui_kind": ui or None,
        "hold_gate": gate.get("why"),
        "hands_off": not touch,
        "triage": triage,
        "triage_need": triage.get("need"),
    }


def refresh_assignment_on_correct(
    assignment: dict[str, Any] | None,
    *,
    identity: dict[str, Any] | None = None,
    recording: bool = False,
    instance_id: str | None = None,
    root: Any = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Recompute board action from live identity (stale player_state lags).

    When identity proves the board channel, persist ``verified_channel_id`` so
    the next tick (and watchdog stamp-only path) can stay green.
    """
    assignment = dict(assignment or {})
    want_raw = str(assignment.get("channel_id") or "").strip()
    want = want_raw.upper()
    # No named board contract → hold, never schedule_retune thrash.
    if want in {"", "ON_AIR", "ON_AIR_CONTINUE"}:
        assignment["on_correct_channel"] = True
        assignment["action"] = "hold"
        assignment["touch_channel"] = False
        assignment["hold_if_on_air"] = True
        assignment["no_board_contract"] = True
        return assignment
    try:
        from .recording_schedule import board_channel_decision, _want_local_network

        pl = dict(assignment.get("player_state") or {})
        ident = identity or {}
        matched = False
        match_via = ""
        if ident:
            if ident.get("network"):
                pl["local_network"] = ident.get("network")
            if ident.get("calls"):
                pl["local_calls"] = ident.get("calls")
            if ident.get("market") or ident.get("city"):
                pl["local_market"] = ident.get("market") or ident.get("city")
            if ident.get("program_key") or ident.get("program_title"):
                pl["program_key"] = ident.get("program_key") or ident.get(
                    "program_title"
                )
            if ident.get("selected_title"):
                pl["selected_title"] = ident.get("selected_title")
            if ident.get("ui_kind"):
                pl["ui_kind"] = ident.get("ui_kind")
            want_net = _want_local_network(assignment)
            got_net = str(ident.get("network") or "").upper()
            ui = str(ident.get("ui_kind") or pl.get("ui_kind") or "").lower()
            # Live match clears a stale foreign intended_hold stamp.
            if want_net and got_net == want_net and ui.startswith("player"):
                pl["intended_hold_channel_id"] = want
                pl["last_reason"] = "identity_on_air_healthy"
                pl["ok"] = True
                matched = True
                match_via = "local_network"
            elif (
                (want.startswith("ESPN") or want.startswith("CFB"))
                and ui.startswith("player")
                and (
                    "ESPN" in str(ident.get("selected_title") or "").upper()
                    or "ESPN" in str(ident.get("network") or "").upper()
                    or str(ident.get("channel_id") or "").upper().startswith("ESPN")
                )
            ):
                # Require ESPN-named chrome — a generic "team at team" game
                # on another network must not self-certify the ESPN seat.
                pl["intended_hold_channel_id"] = want
                pl["last_reason"] = "identity_on_air_healthy"
                pl["ok"] = True
                matched = True
                match_via = "espn_chrome"
            elif (
                ui.startswith("player")
                and str(ident.get("channel_id") or "").upper() == want
            ):
                pl["intended_hold_channel_id"] = want
                pl["last_reason"] = "identity_on_air_healthy"
                pl["ok"] = True
                matched = True
                match_via = "channel_id"
        decided = board_channel_decision(pl or None, assignment, recording=recording)
        assignment.update(decided)
        assignment["player_state"] = pl or assignment.get("player_state")
        if (
            persist
            and matched
            and bool(assignment.get("on_correct_channel"))
            and instance_id
        ):
            try:
                from .heartbeat_fix import stamp_verified_channel

                stamp_verified_channel(
                    instance_id,
                    want,
                    root=root,
                    via=match_via or "identity",
                    identity=ident or pl,
                    require_identity=True,
                )
                import time as _time

                pl["verified_channel_id"] = want
                pl["verified_unix"] = _time.time()
                pl["verified_via"] = match_via or "identity"
                assignment["player_state"] = pl
            except Exception:
                pass
    except Exception:
        return assignment
    return assignment


def load_assignment_for_instance(
    instance_id: str, *, root: Any = None
) -> dict[str, Any]:
    """Best-effort current board assignment for this player."""
    try:
        from .config import ensure_data_layout
        from .recording_schedule import schedule_path
        import json

        root = ensure_data_layout(root)
        path = schedule_path(root)
        if not path.is_file():
            return {}
        board = json.loads(path.read_text(encoding="utf-8"))
        for row in board.get("assignments") or []:
            if str(row.get("instance_id") or "") == str(instance_id):
                return dict(row)
    except Exception:
        return {}
    return {}


def assignment_for_tick(
    instance_id: str,
    *,
    root: Any = None,
    recording: bool | None = None,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Board row + live identity refresh — single source for desk/watchdog/scoreboard."""
    from .config import ensure_data_layout
    from .locks import get_lock

    root = ensure_data_layout(root)
    asg = load_assignment_for_instance(instance_id, root=root) or {}
    if recording is None:
        lk = get_lock("streamers", instance_id, root=root)
        sid = str((lk or {}).get("session_id") or "")
        recording = bool(sid) and not sid.startswith("starting_")
    return refresh_assignment_on_correct(
        asg,
        identity=identity,
        recording=bool(recording),
        instance_id=instance_id,
        root=root,
        # Watchdog stamp-only path must not rewrite state every minute.
        persist=bool(identity),
    )
