"""Command center: status → one triage need → one subroutine → before/after outcome.

Minute desk uses this so we can see who fixed or broke the picture:

  green          → hold (no ADB)
  fix_fullscreen → punch intended row to FS
  fix_channel    → careful reopen intended (nav)
  fix_picture    → heartbeat picture recover (no force ladder thrash)
  start_record   → capture only (no touch)
  wait_observe   → log only (no touch)

Receipts go to farm_run.jsonl as ``triage_dispatch`` / ``triage_outcome``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .touch_channel import (
    TRIAGE_FIX_CHANNEL,
    TRIAGE_FIX_FULLSCREEN,
    TRIAGE_FIX_PICTURE,
    TRIAGE_NONE,
    TRIAGE_START_RECORD,
    TRIAGE_WAIT_OBSERVE,
    evaluate_player_status,
    load_assignment_for_instance,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(event: str, *, instance_id: str, ok: bool | None, detail: str, extra: dict, root: Path) -> None:
    try:
        from .farm_ops import emit

        emit(
            event,
            detail=detail,
            instance_id=instance_id,
            ok=ok,
            extra=extra,
            root=root,
        )
    except Exception:
        pass


def _append_triage_log(row: dict[str, Any], root: Path) -> None:
    path = ensure_data_layout(root) / "indexes" / "triage_outcomes.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _snapshot(
    instance_id: str,
    *,
    root: Path,
    assignment: dict[str, Any] | None,
    lock: dict[str, Any] | None,
) -> dict[str, Any]:
    """Read-only-ish health + status for before/after compare."""
    from .farm_loop import identity_on_air_health
    from .locks import get_lock

    lock = lock if lock is not None else get_lock("streamers", instance_id, root=root)
    sid = str((lock or {}).get("session_id") or "") or None
    # Pass session_id so probe skips chrome dump / soft duplicate on live takes.
    health = identity_on_air_health(
        instance_id, root=root, session_id=sid, save_shot=False
    )
    assignment = assignment if assignment is not None else load_assignment_for_instance(
        instance_id, root=root
    )
    status = evaluate_player_status(
        assignment=assignment,
        lock=lock,
        health=health,
        heartbeat_reason=str(health.get("reason") or ""),
        schedule_action=str((assignment or {}).get("action") or "") or None,
        ui_kind=str((health.get("probe") or {}).get("ui_kind") or "") or None,
    )
    return {
        "health_ok": bool(health.get("ok")),
        "reason": health.get("reason"),
        "ui_kind": (health.get("probe") or {}).get("ui_kind"),
        "status": status.get("status"),
        "triage_need": status.get("triage_need"),
        "on_correct_channel": status.get("on_correct_channel"),
        "recording": status.get("recording"),
        "player_status": status,
        "health": health,
        "assignment": assignment,
        "lock": lock,
    }


def _label_for(assignment: dict[str, Any] | None) -> str | None:
    a = assignment or {}
    for key in ("label", "guide_name", "shortcut_id", "channel_id", "nav_route"):
        val = a.get(key)
        if val:
            return str(val)
    return None


def _capture_live_skip(instance_id: str, *, root: Path, subroutine: str, root_cause: str) -> dict[str, Any] | None:
    try:
        from .adb_gate import refuse_mutate

        why = refuse_mutate(instance_id, root=root, op=subroutine)
        if why:
            return {
                "ok": True,
                "subroutine": subroutine,
                "root_cause": root_cause,
                "skipped": True,
                "reason": why,
                "lesson": "Capture owns the box — no ADB punch/nav/ladder while locked.",
            }
    except Exception:
        pass
    return None


def _dump_dead_or_offline_skip(
    instance_id: str,
    *,
    root: Path,
    subroutine: str,
    root_cause: str,
    assignment: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Skip picture/guide punches when ADB is blind (dump_dead / device offline)."""
    ui = str((assignment or {}).get("ui_kind") or (assignment or {}).get("player_status_why") or "").lower()
    why = str((assignment or {}).get("why") or (assignment or {}).get("last_reason") or "").lower()
    if "dump_dead" in ui or "dump_dead" in why or "device_offline" in why:
        return {
            "ok": True,
            "subroutine": subroutine,
            "root_cause": root_cause,
            "skipped": True,
            "reason": "dump_dead_or_offline",
            "lesson": "ADB dump is dead/offline — wait; do not punch picture/guide.",
        }
    try:
        from .instances import get_instance, adb, connect_adb

        inst = get_instance(instance_id, root)
        connect_adb(inst)
        code, out = adb(inst, ["get-state"], timeout=8)
        state = str(out or "").strip().lower()
        if code != 0 or not state.startswith("device"):
            return {
                "ok": True,
                "subroutine": subroutine,
                "root_cause": root_cause,
                "skipped": True,
                "reason": f"device_offline:{state or code}",
                "lesson": "Device offline — skip triage ADB.",
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": True,
            "subroutine": subroutine,
            "root_cause": root_cause,
            "skipped": True,
            "reason": f"device_offline:{exc}"[:120],
            "lesson": "Device offline — skip triage ADB.",
        }
    return None


def _fix_fullscreen(instance_id: str, *, root: Path, assignment: dict[str, Any]) -> dict[str, Any]:
    skipped = _capture_live_skip(
        instance_id, root=root, subroutine="fix_fullscreen", root_cause="not_fullscreen"
    )
    if skipped:
        return skipped
    skipped = _dump_dead_or_offline_skip(
        instance_id,
        root=root,
        subroutine="fix_fullscreen",
        root_cause="not_fullscreen",
        assignment=assignment,
    )
    if skipped:
        return skipped
    from .instances import get_instance
    from .streamers_nav import atom_double_open_channel, observe

    inst = get_instance(instance_id, root)
    label = _label_for(assignment)
    obs = observe(inst, root=root, traj_id="triage_fs", step=0, tag="pre")
    punch = atom_double_open_channel(inst, obs, match=label)
    after = observe(inst, root=root, traj_id="triage_fs", step=1, tag="post")
    place = str(after.get("place") or "")
    ok = place.startswith("player")
    return {
        "ok": ok,
        "subroutine": "atom_double_open_channel",
        "root_cause": "not_fullscreen",
        "place": place,
        "match": label,
        "punch": {
            "ok": punch.get("ok") if isinstance(punch, dict) else None,
            "chosen": (punch or {}).get("chosen") if isinstance(punch, dict) else None,
        },
    }


def _fix_channel(instance_id: str, *, root: Path, assignment: dict[str, Any]) -> dict[str, Any]:
    from .heartbeat_fix import _reopen_channel
    from .locks import get_lock

    skipped = _capture_live_skip(
        instance_id, root=root, subroutine="reopen_channel", root_cause="wrong_channel"
    )
    if skipped:
        return skipped
    lock = get_lock("streamers", instance_id, root=root) or {}
    sid = str(lock.get("session_id") or "")
    # Live take (incl. starting_): never nav/reopen.
    if sid:
        return {
            "ok": True,
            "subroutine": "_reopen_channel",
            "root_cause": "wrong_channel",
            "skipped": True,
            "reason": "capture_live_no_reopen",
            "lesson": "Recording owns the box — restore FS by hand or stop the take first.",
        }
    job = dict(assignment)
    if lock.get("job_id"):
        job.setdefault("job_id", lock.get("job_id"))
    # Allow reopen for this careful dispatch only when not capturing.
    job["touch_channel"] = True
    job["hold_if_on_air"] = False
    out = _reopen_channel(
        instance_id,
        job=job,
        channel_id=str(assignment.get("channel_id") or "") or None,
        shortcut_id=str(assignment.get("shortcut_id") or "") or None,
        root=root,
        reason="force_retune",
        force=True,
    )
    return {
        "ok": bool(out.get("ok")) and not out.get("skipped"),
        "subroutine": "_reopen_channel",
        "root_cause": "wrong_channel",
        "via": out.get("via"),
        "nav_route": out.get("nav_route"),
        "skipped": out.get("skipped"),
        "error": out.get("error"),
        "reason": out.get("reason"),
    }


def _fix_picture(instance_id: str, *, root: Path, assignment: dict[str, Any]) -> dict[str, Any]:
    skipped = _capture_live_skip(
        instance_id, root=root, subroutine="fix_picture", root_cause="picture_break"
    )
    if skipped:
        return skipped
    skipped = _dump_dead_or_offline_skip(
        instance_id,
        root=root,
        subroutine="fix_picture",
        root_cause="picture_break",
        assignment=assignment,
    )
    if skipped:
        return skipped
    from .heartbeat_fix import fix_instance_if_failing

    # force=False so quiet-hold / cooldown still work — one careful step.
    fixed = fix_instance_if_failing(instance_id, root=root, force=False)
    return {
        "ok": bool(fixed.get("ok")),
        "subroutine": "fix_instance_if_failing",
        "root_cause": "picture_break",
        "reason": fixed.get("reason"),
        "steps": [
            s.get("step")
            for s in (fixed.get("steps") or [])
            if isinstance(s, dict)
        ][:12],
    }


def _start_record(
    instance_id: str,
    *,
    root: Path,
    minutes: float,
    lock: dict[str, Any] | None,
) -> dict[str, Any]:
    sid = str((lock or {}).get("session_id") or "")
    if sid and not sid.startswith("starting_"):
        return {
            "ok": True,
            "subroutine": "already_recording",
            "root_cause": "start_record",
            "session_id": sid,
            "skipped": True,
        }
    from .farm_loop import start_on_air_record
    from .touch_channel import load_assignment_for_instance

    asg = load_assignment_for_instance(instance_id, root=root) or {}
    channel_id = str(asg.get("channel_id") or "") or "ON_AIR_CONTINUE"
    need_open = asg.get("on_correct_channel") is not True or str(
        asg.get("action") or ""
    ).lower() in {"retune", "open"}
    if need_open and channel_id.upper() not in {"", "ON_AIR", "ON_AIR_CONTINUE"}:
        from .desk_orchestrator import restart_frozen_take

        started = restart_frozen_take(
            instance_id,
            root=root,
            minutes=minutes,
            channel_id=channel_id,
            why="schedule_open",
            want_record=True,
        )
        return {
            "ok": bool(started.get("ok")),
            "subroutine": "restart_frozen_take",
            "root_cause": "start_record",
            "session_id": (started.get("started") or {}).get("session_id"),
            "pid": (started.get("started") or {}).get("pid"),
            "error": started.get("error") or started.get("reason"),
            "channel_id": channel_id,
        }

    started = start_on_air_record(
        instance_id=instance_id,
        minutes=minutes,
        channel_id=channel_id,
        detach=True,
        root=root,
    )
    return {
        "ok": bool(started.get("ok")),
        "subroutine": "start_on_air_record",
        "root_cause": "start_record",
        "session_id": started.get("session_id"),
        "pid": started.get("pid"),
        "error": started.get("error"),
        "channel_id": channel_id,
    }


def dispatch_triage(
    instance_id: str,
    *,
    root: Path | None = None,
    minutes: float = 20.0,
    want_record: bool = True,
    allow_touch: bool = True,
    player_status: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run exactly one triage subroutine and compare before/after.

    Returns a receipt with ``need``, ``before``, ``after``, ``outcome``
    (fixed | broke | unchanged | held | skipped).
    """
    root = ensure_data_layout(root)
    before = before or _snapshot(instance_id, root=root, assignment=None, lock=None)
    status = player_status or before.get("player_status") or {}
    need = str(status.get("triage_need") or TRIAGE_WAIT_OBSERVE)
    assignment = dict(before.get("assignment") or {})
    lock = before.get("lock")

    _emit(
        "triage_dispatch",
        instance_id=instance_id,
        ok=True,
        detail=need,
        extra={
            "status": status.get("status"),
            "why": status.get("why"),
            "before_reason": before.get("reason"),
            "before_ui": before.get("ui_kind"),
        },
        root=root,
    )

    action: dict[str, Any]
    if need == TRIAGE_NONE or status.get("status") == "green":
        action = {
            "ok": True,
            "subroutine": "hold_green",
            "root_cause": "none",
            "skipped": True,
        }
    elif need == TRIAGE_WAIT_OBSERVE:
        action = {
            "ok": True,
            "subroutine": "wait_observe",
            "root_cause": "unproven",
            "skipped": True,
            "detail": (status.get("triage") or {}).get("detail"),
        }
    elif not allow_touch and need in {
        TRIAGE_FIX_FULLSCREEN,
        TRIAGE_FIX_CHANNEL,
        TRIAGE_FIX_PICTURE,
    }:
        action = {
            "ok": False,
            "subroutine": "touch_refused",
            "root_cause": need,
            "skipped": True,
            "detail": "allow_touch_false",
        }
    elif need == TRIAGE_FIX_FULLSCREEN:
        action = _fix_fullscreen(instance_id, root=root, assignment=assignment)
    elif need == TRIAGE_FIX_CHANNEL:
        action = _fix_channel(instance_id, root=root, assignment=assignment)
    elif need == TRIAGE_FIX_PICTURE:
        action = _fix_picture(instance_id, root=root, assignment=assignment)
    elif need == TRIAGE_START_RECORD:
        if not want_record:
            action = {
                "ok": True,
                "subroutine": "start_record",
                "root_cause": "start_record",
                "skipped": True,
                "detail": "want_record_false",
            }
        else:
            action = _start_record(
                instance_id, root=root, minutes=minutes, lock=lock
            )
    else:
        action = {
            "ok": False,
            "subroutine": "unknown_need",
            "root_cause": need,
            "error": f"unhandled triage need: {need}",
        }

    after = _snapshot(instance_id, root=root, assignment=assignment, lock=None)
    outcome = _classify_outcome(need, before, after, action)
    receipt = {
        "ok": bool(action.get("ok")) if outcome != "broke" else False,
        "utc": _now_iso(),
        "instance_id": instance_id,
        "need": need,
        "status_before": before.get("status"),
        "status_after": after.get("status"),
        "before": {
            "reason": before.get("reason"),
            "ui_kind": before.get("ui_kind"),
            "health_ok": before.get("health_ok"),
            "recording": before.get("recording"),
        },
        "after": {
            "reason": after.get("reason"),
            "ui_kind": after.get("ui_kind"),
            "health_ok": after.get("health_ok"),
            "recording": after.get("recording"),
            "triage_need": after.get("triage_need"),
        },
        "action": action,
        "outcome": outcome,
        "root_cause": action.get("root_cause") or need,
        "subroutine": action.get("subroutine"),
        "player_status": status,
        "after_player_status": after.get("player_status"),
    }
    _emit(
        "triage_outcome",
        instance_id=instance_id,
        ok=receipt.get("ok"),
        detail=f"{need}:{outcome}",
        extra={
            "outcome": outcome,
            "subroutine": action.get("subroutine"),
            "root_cause": receipt.get("root_cause"),
            "before": receipt["before"],
            "after": receipt["after"],
        },
        root=root,
    )
    _append_triage_log(receipt, root)
    return receipt


def _classify_outcome(
    need: str,
    before: dict[str, Any],
    after: dict[str, Any],
    action: dict[str, Any],
) -> str:
    if action.get("skipped") and need in {TRIAGE_NONE, TRIAGE_WAIT_OBSERVE}:
        return "held"
    if action.get("skipped"):
        return "skipped"
    if after.get("status") == "green" and before.get("status") != "green":
        return "fixed"
    if before.get("health_ok") and not after.get("health_ok"):
        return "broke"
    if before.get("status") == "green" and after.get("status") != "green":
        return "broke"
    if after.get("health_ok") and not before.get("health_ok"):
        return "fixed"
    if need == TRIAGE_START_RECORD and after.get("recording") and not before.get("recording"):
        return "fixed"
    if after.get("triage_need") == TRIAGE_NONE or after.get("status") == "green":
        return "fixed"
    if bool(action.get("ok")) and after.get("status") == before.get("status"):
        return "unchanged"
    if not action.get("ok"):
        return "broke"
    return "unchanged"
