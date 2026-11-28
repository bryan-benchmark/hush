"""Gate Streamers ADB mutations — booth and board hold refuse thrash ops.

Mutate primitives (heal BACK, launchApp-while-running, guide recover) call
``refuse_mutate`` first. Desk ``triage_command`` is the intentional writer.
"""

from __future__ import annotations

from typing import Any

# Ops that must not run while the board says hold / green / capture live.
HOLD_BLOCKED_OPS = frozenset(
    {
        "heal_back",
        "launch_app",
        "recover_loop_guide",
        "prove_open",
        "guide_refresh",
        "reopen_unproven",
        "nav_ready",
        "windows_relaunch",
        "retarget_clone",
        "fix_picture",
        "fix_fullscreen",
        "fix_heartbeat",
        "reopen_channel",
        "channel_hop",
        "spinner_ladder",
    }
)


def booth_blocks_adb(root: Any = None) -> bool:
    try:
        from .capture_pause import booth_held

        return bool(booth_held(root))
    except Exception:
        return False


def instance_capture_live(instance_id: str | None, root: Any = None) -> bool:
    """True when this box holds any streamers capture lock (incl. starting_).

    ``starting_`` must count as live — otherwise desk can nav/reopen during
    the spin-up window and yank the take before stills land.
    """
    if not instance_id:
        return False
    try:
        from .locks import get_lock

        lock = get_lock("streamers", str(instance_id), root=root)
        return bool(str((lock or {}).get("session_id") or ""))
    except Exception:
        return False


def any_streamers_capture_live(root: Any = None) -> bool:
    """True when any enabled streamers box is capturing (incl. starting_)."""
    try:
        from .instances import list_instances
        from .locks import get_lock

        for row in list_instances(root) or []:
            if not row.get("enabled", True):
                continue
            if str(row.get("source_kind") or "streamers") not in ("streamers", ""):
                continue
            iid = str(row.get("id") or "")
            if not iid:
                continue
            lock = get_lock("streamers", iid, root=root)
            if str((lock or {}).get("session_id") or ""):
                return True
    except Exception:
        return False
    return False


def refuse_mutate(
    instance_id: str | None = None,
    *,
    root: Any = None,
    op: str = "adb",
    allow_booth_owner: bool = False,
    allow_hold_break: bool = False,
) -> str | None:
    """Return a skip reason, or None if the mutation may proceed.

    ``allow_hold_break``: proven freeze recover after capture was stopped —
    yellow/hold board must not block the one picture fix.
    """
    try:
        from .capture_pause import booth_held, is_paused

        if booth_held(root) and not allow_booth_owner:
            pause = is_paused(root)
            return f"booth_held:{pause.get('owner') or 'agent'}:{op}"
    except Exception:
        pass

    if not instance_id or op not in HOLD_BLOCKED_OPS:
        return None

    # Live take owns the box — no BACK / launchApp / nav / window kill.
    # Exception: fix_fullscreen may punch letterbox while tape rolls.
    if instance_capture_live(instance_id, root=root):
        if op == "fix_fullscreen":
            return None
        return f"capture_lock:{op}"

    if allow_hold_break:
        return None

    try:
        from .touch_channel import load_assignment_for_instance

        assignment = load_assignment_for_instance(str(instance_id), root=root)
        if not assignment:
            return None
        status = str(assignment.get("player_status") or "").lower()
        action = str(
            assignment.get("schedule_action")
            or assignment.get("action")
            or ""
        ).lower()
        hands = bool(assignment.get("hands_off"))
        hold = bool(assignment.get("hold_if_on_air", True))
        # No tape + board wants retune/open: seat agent must be allowed to heal
        # dump_dead / section_grid. Yellow hold cosmetics used to block BACK and
        # leave both seats open_failed all morning.
        if action in {"retune", "open"} and not instance_capture_live(
            instance_id, root=root
        ):
            return None
        if status == "red" and action in {"retune", "open"}:
            return None
        if status == "green" or hands or (hold and action == "hold"):
            return f"hands_off:{status or action}:{op}"
    except Exception:
        return None
    return None
