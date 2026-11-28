"""Full-live stream health — audio alone is not enough.

Live means:
  1. capture lock + advancing audio heartbeat
  2. picture not frozen (desk freeze clocks / fresh compare)
  3. optional: on scheduled/booked channel when assignment known

Used by tape_watchdog scoreboard and hard alerts.
"""

from __future__ import annotations

from typing import Any

from .config import ensure_data_layout


def full_live_status(
    instance_id: str,
    *,
    root: Any = None,
    require_correct_channel: bool = False,
) -> dict[str, Any]:
    """Return whether this box is fully live for always-record policy.

    Tape-live = lock + audio + picture. Schedule match is a separate flag
    (``schedule_ok`` / ``schedule_unmet``) — never conflate with tape gap.
    """
    from .desk_freeze import instance_freeze_stuck
    from .farm_loop import lock_audio_still_capturing
    from .locks import get_lock
    from .touch_channel import assignment_for_tick

    root = ensure_data_layout(root)
    lock = get_lock("streamers", instance_id, root=root)
    audio = lock_audio_still_capturing(lock, root)
    freeze = instance_freeze_stuck(instance_id, root=root)
    sid = str((lock or {}).get("session_id") or "")
    recording = bool(sid) and not sid.startswith("starting_")
    # Stamp-only here — never ADB-probe from the 1-minute watchdog path.
    # Desk refresh_assignment_on_correct owns live identity.
    assignment = assignment_for_tick(
        instance_id, root=root, recording=recording, identity=None
    )
    stamped = assignment.get("on_correct_channel")
    board_cid = str(assignment.get("channel_id") or "").upper()
    named_board = board_cid not in {"", "ON_AIR", "ON_AIR_CONTINUE"}
    no_contract = (not named_board) or bool(assignment.get("no_board_contract"))
    # Tri-state for schedule: True / False / unknown (no stamp yet).
    if no_contract:
        channel_ok = True
        channel_unknown = False
        schedule_ok = True
        schedule_unmet = False
    elif stamped is None:
        channel_unknown = True
        # Unproven is not schedule_ok and not channel_ok — tape may still roll.
        channel_ok = False
        schedule_ok = False
        schedule_unmet = True
    else:
        channel_ok = bool(stamped)
        channel_unknown = False
        schedule_ok = bool(stamped)
        schedule_unmet = not bool(stamped)

    audio_ok = bool(audio.get("capturing"))
    # stuck includes aged freeze + flap/sick (instance_freeze_stuck).
    picture_ok = not bool(freeze.get("stuck") or freeze.get("sick"))

    reasons: list[str] = []
    if not lock:
        reasons.append("no_lock")
    if not audio_ok:
        reasons.append(str(audio.get("why") or "audio_dead"))
    if not picture_ok:
        reasons.append(
            str(
                freeze.get("stuck_reason")
                or f"picture_frozen:{int(freeze.get('freeze_age_s') or 0)}s"
            )
        )

    tape_live = bool(lock) and audio_ok and picture_ok
    # Legacy: require_correct_channel=True folds schedule into live.
    if require_correct_channel and not channel_ok:
        reasons.append("wrong_channel" if stamped is False else "channel_unproven")
        live = tape_live and channel_ok
    else:
        live = tape_live
        if tape_live and schedule_unmet:
            reasons.append(
                "schedule_unmet" if stamped is False else "channel_unproven"
            )

    why = "full_live" if (live and schedule_ok) else ("+".join(reasons) or "not_live")
    if live and schedule_ok and not reasons:
        why = "full_live"
    elif tape_live and schedule_unmet and not (set(reasons) - {"schedule_unmet", "channel_unproven"}):
        why = "tape_ok_schedule_unmet" if stamped is False else "tape_ok_channel_unproven"

    return {
        "ok": True,
        "instance_id": instance_id,
        "live": live,
        "tape_live": tape_live,
        "audio_ok": audio_ok,
        "picture_ok": picture_ok,
        "channel_ok": channel_ok,
        "channel_unknown": channel_unknown,
        "schedule_ok": schedule_ok,
        "schedule_unmet": schedule_unmet,
        "on_correct_channel": stamped,
        "session_id": (lock or {}).get("session_id"),
        "channel_id": assignment.get("channel_id"),
        "freeze_age_s": freeze.get("freeze_age_s"),
        "sick": bool(freeze.get("sick")),
        "needs_recover": bool(freeze.get("needs_recover")),
        "why": why,
        "audio": audio,
        "freeze": freeze,
    }
