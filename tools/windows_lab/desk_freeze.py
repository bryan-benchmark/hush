"""Desk freeze gate — tick-to-tick 0% screen change → recover.

Why this exists
---------------
Heartbeat freeze clocks only arm when ``probe_streamers_down(save_shot=True)``
runs a double screencap. Locked busy desk ticks used ``save_shot=False``, and
``frame-watch watch`` analyzes a single snap with no ``prev_path``, so a hard
frozen CNN/player never started ``freeze_since``. Booth holds also skip ADB.

Contract
--------
- Every desk instance tick (busy or idle) takes one screencap and compares it
  to the previous desk tick frame for that instance.
- ``last_motion_utc`` advances only when pixels change (mean_diff ≥ 2.5 or hash
  differs). Age = now − last_motion.
- Kick-in: age ≥ ``HUSH_FRAME_FREEZE_S`` (default 60s) → ``needs_recover``.
- Flap/sick: play→freeze→twitch→freeze never hits 60s clean; rolling freeze
  episodes + low median motion mark the player sick and recover the same way.
- After recover: ``motion_proof_needed`` until N consecutive moving probes;
  restart cooldown avoids restart loops.
- Atomic ``farm_run`` events: ``desk_freeze_baseline``, ``desk_freeze_probe``,
  ``desk_freeze_motion``, ``desk_freeze_stuck``, ``desk_freeze_fix``.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ts() -> float:
    return time.time()


def freeze_limit_s() -> float:
    try:
        from .heartbeat_fix import frame_freeze_s

        return float(frame_freeze_s())
    except Exception:  # noqa: BLE001
        return float(os.environ.get("HUSH_FRAME_FREEZE_S") or 60)


# Flap / sick-player (laggy: works a moment then freezes again).
NEAR_FROZEN_DIFF = float(os.environ.get("OHUSH_NEAR_FROZEN_DIFF") or 5.0)
FLAP_WINDOW_S = float(os.environ.get("OHUSH_FREEZE_FLAP_WINDOW_S") or 600.0)
FLAP_EPISODES_SICK = int(os.environ.get("OHUSH_FREEZE_FLAP_EPISODES") or 2)
DIFF_HISTORY_N = int(os.environ.get("OHUSH_FREEZE_DIFF_HISTORY") or 8)
MOTION_STREAK_CLEAR = int(os.environ.get("OHUSH_MOTION_STREAK_CLEAR") or 3)
RECOVER_COOLDOWN_S = float(os.environ.get("OHUSH_FREEZE_RECOVER_COOLDOWN_S") or 90.0)
# After this many recovers in the flap window → long hold (stop restart storm).
RECOVER_STORM_MAX = int(os.environ.get("OHUSH_FREEZE_RECOVER_STORM_MAX") or 3)
RECOVER_STORM_HOLD_S = float(os.environ.get("OHUSH_FREEZE_STORM_HOLD_S") or 900.0)


def _state_path(root: Path) -> Path:
    return root / "indexes" / "desk_freeze_state.json"


def _frame_dir(root: Path) -> Path:
    d = root / "work" / "desk_freeze"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_id(instance_id: str) -> str:
    return re.sub(r"[^\w\-]+", "_", instance_id.strip()) or "instance"


def _frame_path(root: Path, instance_id: str) -> Path:
    return _frame_dir(root) / f"{_safe_id(instance_id)}.png"


def _with_freeze_lock(root: Path, fn):
    """Exclusive lock around freeze state RMW (desk + watchdog + restart)."""
    import os
    import time as _time

    lock_path = _state_path(root).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = _time.time() + 10.0
    fd = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if _time.time() >= deadline:
                try:
                    lock_path.unlink(missing_ok=True)  # type: ignore[call-arg]
                except TypeError:
                    if lock_path.is_file():
                        lock_path.unlink()
                except OSError:
                    pass
                if _time.time() >= deadline + 2:
                    return fn()
            _time.sleep(0.05)
    try:
        return fn()
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            lock_path.unlink(missing_ok=True)  # type: ignore[call-arg]
        except TypeError:
            if lock_path.is_file():
                lock_path.unlink()
        except OSError:
            pass


def _load_state(root: Path) -> dict[str, Any]:
    path = _state_path(root)
    if not path.is_file():
        return {"instances": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"instances": {}}
    if not isinstance(data, dict):
        return {"instances": {}}
    data.setdefault("instances", {})
    # Drop junk keys that are not real instance ids (e.g. "player 1").
    inst = data.get("instances") or {}
    if isinstance(inst, dict):
        cleaned = {
            k: v
            for k, v in inst.items()
            if isinstance(v, dict) and str(k).strip() and " " not in str(k)
        }
        data["instances"] = cleaned
    return data


def _save_state(state: dict[str, Any], root: Path) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)

    def _do() -> None:
        path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")

    _with_freeze_lock(root, _do)


def clear_freeze_baseline(
    instance_id: str,
    *,
    root: Path | None = None,
    bump_recover: bool = True,
) -> dict[str, Any]:
    """After recover/restart: re-baseline frame, keep flap history, require motion proof.

    ``bump_recover=False`` when only resetting the frame mid-pipeline (avoid
    double-counting storm caps).
    """
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    now = _now_ts()
    recovers = int(row.get("recover_count") or 0)
    prev_until = float(row.get("recover_cooldown_until") or 0)
    if bump_recover:
        recovers += 1
        # Storm brake: after N recovers, long hold so watchdog/desk stop thrashing.
        if recovers >= RECOVER_STORM_MAX:
            cooldown = RECOVER_STORM_HOLD_S
            storm_hold = True
        else:
            cooldown = RECOVER_COOLDOWN_S
            storm_hold = False
        until = now + cooldown
    else:
        # Frame re-baseline mid-pipeline — do not arm a new cooldown that
        # blocks the next schedule_open (that starved ABC opens).
        cooldown = max(0.0, prev_until - now)
        storm_hold = bool(row.get("storm_hold")) or recovers >= RECOVER_STORM_MAX
        until = prev_until
    row.update(
        {
            "stuck": False,
            "sick": True,
            "stuck_reason": (
                f"storm_hold:{recovers}>={RECOVER_STORM_MAX}"
                if storm_hold
                else "awaiting_motion_proof"
            ),
            "frozen_now": False,
            "freeze_age_s": 0.0,
            "last_motion_unix": now,
            "last_motion_utc": _now_iso(),
            "capture_fail_streak": 0,
            "motion_streak": 0,
            "motion_proof_needed": True,
            "recover_count": recovers,
            "recover_cooldown_until": until,
            "last_recover_unix": now if bump_recover else row.get("last_recover_unix"),
            "last_recover_utc": _now_iso() if bump_recover else row.get("last_recover_utc"),
            "storm_hold": storm_hold,
            "needs_recover": False,  # don't re-arm during proof/hold
            # Clear low-motion history so cooldown end does not re-sick immediately.
            "diff_history": [],
            "median_diff": None,
            "near_frozen": False,
            # Entering storm earns one yield; otherwise clear the latch.
            "storm_yield_used": False,
        }
    )
    state.setdefault("instances", {})[instance_id] = row
    _save_state(state, root)
    prev = _frame_path(root, instance_id)
    removed = False
    if prev.is_file():
        try:
            prev.unlink()
            removed = True
        except OSError:
            pass
    return {
        "ok": True,
        "instance_id": instance_id,
        "frame_cleared": removed,
        "motion_proof_needed": True,
        "recover_count": recovers,
        "cooldown_s": cooldown,
        "storm_hold": storm_hold,
    }


def arm_schedule_open_cooldown(
    instance_id: str,
    *,
    root: Path | None = None,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Brake after a failed schedule open — no storm bump.

    Backoff: 90s → 10m → 30m across consecutive fails so a 10m desk tick
    cannot immediately re-enter the same broken open.
    """
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    now = _now_ts()
    fails = int(row.get("schedule_open_fail_n") or 0) + 1
    row["schedule_open_fail_n"] = fails
    if seconds is None:
        if fails <= 1:
            seconds = 90.0
        elif fails == 2:
            seconds = 600.0
        else:
            seconds = 1800.0
    seconds = float(seconds)
    until = now + seconds
    row["recover_cooldown_until"] = max(float(row.get("recover_cooldown_until") or 0), until)
    row["stuck_reason"] = f"schedule_open_cooldown:{int(seconds)}s"
    row["motion_proof_needed"] = True
    state.setdefault("instances", {})[instance_id] = row
    _save_state(state, root)
    return {
        "ok": True,
        "cooldown_s": seconds,
        "fail_n": fails,
        "until": row["recover_cooldown_until"],
    }


def schedule_open_fail_n(instance_id: str, *, root: Path | None = None) -> int:
    """How many consecutive schedule opens have failed on this seat."""
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    try:
        return int(row.get("schedule_open_fail_n") or 0)
    except (TypeError, ValueError):
        return 0


def clear_schedule_open_fails(
    instance_id: str,
    *,
    root: Path | None = None,
) -> None:
    """Reset open-fail backoff after a successful schedule open / beachball retry."""
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    changed = False
    if "schedule_open_fail_n" in row:
        row.pop("schedule_open_fail_n", None)
        changed = True
    # Beachball must not sit behind an open-fail cooldown that hides guide/home.
    if float(row.get("recover_cooldown_until") or 0) > 0:
        stuck = str(row.get("stuck_reason") or "")
        if stuck.startswith("schedule_open_cooldown") or stuck.startswith("storm_hold"):
            row["recover_cooldown_until"] = 0
            row["storm_hold"] = False
            row["motion_proof_needed"] = False
            if stuck.startswith("schedule_open_cooldown"):
                row.pop("stuck_reason", None)
            changed = True
    if not changed:
        return
    state.setdefault("instances", {})[instance_id] = row
    _save_state(state, root)


def recover_allowed(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """Whether restart_frozen_take / watchdog may mutate this box now."""
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    now = _now_ts()
    until = float(row.get("recover_cooldown_until") or 0)
    in_cooldown = now < until
    storm = bool(row.get("storm_hold")) or int(row.get("recover_count") or 0) >= RECOVER_STORM_MAX
    proof = bool(row.get("motion_proof_needed"))
    allowed = not in_cooldown
    why = "ok"
    stuck_reason = str(row.get("stuck_reason") or "")
    storm_yield = False
    # Escape hatch: storm brake left the seat still frozen — allow one restart
    # so desk/seat_agent are not deadlocked for the full 900s hold.
    if storm and in_cooldown and not bool(row.get("storm_yield_used")):
        still_frozen = bool(row.get("stuck")) or float(row.get("freeze_age_s") or 0) >= 60.0
        if still_frozen or stuck_reason.startswith("picture_frozen"):
            allowed = True
            storm_yield = True
            why = "storm_yield_frozen"
    if not storm_yield:
        if storm and in_cooldown:
            why = f"storm_hold:{int(until - now)}s"
        elif in_cooldown and stuck_reason.startswith("schedule_open_cooldown"):
            why = f"schedule_open_cooldown:{int(until - now)}s"
        elif in_cooldown and proof:
            why = f"awaiting_motion_proof:{int(until - now)}s"
        elif in_cooldown:
            why = f"recover_cooldown:{int(until - now)}s"
    return {
        "ok": allowed,
        "allowed": allowed,
        "why": why,
        "in_cooldown": in_cooldown,
        "storm_hold": storm,
        "storm_yield": storm_yield,
        "motion_proof_needed": proof,
        "recover_count": int(row.get("recover_count") or 0),
        "cooldown_remaining_s": max(0.0, until - now),
    }


def mark_storm_yield_used(instance_id: str, *, root: Path | None = None) -> None:
    """Consume the one storm-yield restart so we do not loop forever."""
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    row["storm_yield_used"] = True
    state.setdefault("instances", {})[instance_id] = row
    _save_state(state, root)


def instance_freeze_stuck(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """Read last desk freeze state (no new screencap) — for watchdog scoreboard.

    Aged freeze / flap sick counts. Pure ``awaiting_motion_proof`` during cooldown
    is transitional — not a fresh freeze that should restart again.
    """
    root = ensure_data_layout(root)
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    age = float(row.get("freeze_age_s") or 0)
    limit = freeze_limit_s()
    aged = bool(row.get("stuck")) or age >= limit
    proof = bool(row.get("motion_proof_needed"))
    in_cooldown = _now_ts() < float(row.get("recover_cooldown_until") or 0)
    reason = str(row.get("stuck_reason") or "")
    # awaiting_motion_proof alone must NOT zero the scoreboard — tape can be
    # live while motion streak climbs. Cooldown after recover is also soft.
    awaiting_only = proof and reason.startswith("awaiting_motion_proof") and not aged
    transitional = (proof and in_cooldown and not aged) or awaiting_only
    sick = (bool(row.get("sick")) or aged) and not transitional
    return {
        "stuck": sick,
        "aged_freeze": aged,
        "sick": sick,
        "freeze_age_s": age,
        "stuck_reason": row.get("stuck_reason"),
        "frame_freeze_s": limit,
        "flap_episodes": int(row.get("flap_episodes_n") or 0),
        "motion_proof_needed": proof,
        "motion_streak": int(row.get("motion_streak") or 0),
        "needs_recover": bool(row.get("needs_recover")) and not in_cooldown,
        "recover_count": int(row.get("recover_count") or 0),
        "in_cooldown": in_cooldown,
        "storm_hold": bool(row.get("storm_hold")),
        "transitional_proof": transitional,
    }


def _emit(event: str, *, instance_id: str, ok: bool | None = None, detail: str = "", extra: dict[str, Any] | None = None, root: Path | None = None) -> None:
    try:
        from .farm_ops import emit

        emit(
            event,
            detail=detail or event,
            instance_id=instance_id,
            ok=ok,
            extra={"desk_step": event.replace("desk_", "", 1), **(extra or {})},
            root=root,
        )
    except Exception:  # noqa: BLE001
        pass


def capture_freeze_frame(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """One ADB screencap for freeze compare. Returns path or error."""
    root = ensure_data_layout(root)
    try:
        from .instances import adb_bytes, connect_adb, get_instance
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"import:{exc}"}

    try:
        instance = get_instance(instance_id, root)
        connect_adb(instance)
        code, png, err = adb_bytes(instance, ["exec-out", "screencap", "-p"], timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"screencap:{exc}"}
    if code != 0 or not png or len(png) < 200:
        return {"ok": False, "error": f"screencap_fail:code={code}:{err}"}
    dest = _frame_dir(root) / f"{_safe_id(instance_id)}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.png"
    sig = png.find(b"\x89PNG")
    dest.write_bytes(png[sig:] if sig >= 0 else png)
    return {"ok": True, "path": str(dest), "bytes": len(png)}


def compare_to_prev(
    instance_id: str,
    frame_path: Path,
    *,
    root: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Update freeze clocks from ``frame_path`` vs last stored desk frame.

    Pure state machine (no ADB) — unit-testable.
    """
    root = ensure_data_layout(root)
    now_ts = float(now_ts if now_ts is not None else _now_ts())
    limit = freeze_limit_s()
    state = _load_state(root)
    row = dict((state.get("instances") or {}).get(instance_id) or {})
    prev_path = _frame_path(root, instance_id)
    from .frame_watch import freeze_score

    steps: list[dict[str, Any]] = []
    if not prev_path.is_file():
        # Baseline — copy as prev; motion clock starts now (unknown history).
        prev_path.write_bytes(Path(frame_path).read_bytes())
        row.update(
            {
                "last_motion_utc": _now_iso(),
                "last_motion_unix": now_ts,
                "last_probe_utc": _now_iso(),
                "last_probe_unix": now_ts,
                "last_frame": str(prev_path),
                "frozen_now": False,
                "freeze_age_s": 0.0,
                "mean_diff": None,
                "method": "baseline",
                "stuck": False,
                "stuck_reason": None,
            }
        )
        state.setdefault("instances", {})[instance_id] = row
        _save_state(state, root)
        out = {
            "ok": True,
            "instance_id": instance_id,
            "baseline": True,
            "frozen_now": False,
            "freeze_age_s": 0.0,
            "frame_freeze_s": limit,
            "needs_recover": False,
            "mean_diff": None,
            "method": "baseline",
            "frame": str(prev_path),
            "steps": steps,
            "checked_utc": _now_iso(),
        }
        _emit(
            "desk_freeze_baseline",
            instance_id=instance_id,
            ok=True,
            detail="first desk freeze frame stored",
            extra={"frame_freeze_s": limit},
            root=root,
        )
        steps.append({"step": "desk_freeze_baseline", "ok": True})
        _emit(
            "desk_freeze_probe",
            instance_id=instance_id,
            ok=True,
            detail="baseline",
            extra={k: out[k] for k in ("frozen_now", "freeze_age_s", "frame_freeze_s", "needs_recover", "method")},
            root=root,
        )
        steps.append({"step": "desk_freeze_probe", "ok": True, "baseline": True})
        out["steps"] = steps
        return out

    score = freeze_score(prev_path, Path(frame_path))
    if not score.get("ok"):
        out = {
            "ok": False,
            "instance_id": instance_id,
            "error": score.get("error") or "freeze_score_failed",
            "needs_recover": False,
            "steps": [{"step": "desk_freeze_probe", "ok": False, "error": score.get("error")}],
            "checked_utc": _now_iso(),
        }
        _emit(
            "desk_freeze_probe",
            instance_id=instance_id,
            ok=False,
            detail=str(score.get("error") or "freeze_score_failed"),
            extra={"score": score},
            root=root,
        )
        return out

    frozen_now = bool(score.get("frozen"))
    mean_diff_raw = score.get("mean_diff")
    try:
        mean_diff = float(mean_diff_raw) if mean_diff_raw is not None else 0.0
    except (TypeError, ValueError):
        mean_diff = 0.0
    method = str(score.get("method") or "pil_mean_diff")
    was_stuck = bool(row.get("stuck"))
    was_frozen = bool(row.get("frozen_now"))
    near_frozen = bool(frozen_now or mean_diff < NEAR_FROZEN_DIFF)

    if frozen_now:
        last_motion = float(row.get("last_motion_unix") or now_ts)
        if not row.get("last_motion_unix"):
            try:
                last_motion = float(prev_path.stat().st_mtime)
            except OSError:
                last_motion = now_ts
            row["last_motion_unix"] = last_motion
            row["last_motion_utc"] = datetime.fromtimestamp(
                last_motion, tz=timezone.utc
            ).isoformat()
        freeze_age = max(0.0, now_ts - last_motion)
        motion_streak = 0
    else:
        row["last_motion_unix"] = now_ts
        row["last_motion_utc"] = _now_iso()
        freeze_age = 0.0
        if near_frozen:
            motion_streak = 0
        else:
            motion_streak = int(row.get("motion_streak") or 0) + 1
        if was_stuck or was_frozen:
            _emit(
                "desk_freeze_motion",
                instance_id=instance_id,
                ok=True,
                detail=f"pixels moving mean_diff={mean_diff}",
                extra={"mean_diff": mean_diff, "method": method, "motion_streak": motion_streak},
                root=root,
            )
            steps.append(
                {
                    "step": "desk_freeze_motion",
                    "ok": True,
                    "mean_diff": mean_diff,
                    "motion_streak": motion_streak,
                }
            )

    # Rolling freeze episodes (flap): entering a freeze starts an episode.
    episodes = [
        float(t)
        for t in (row.get("flap_episodes") or [])
        if isinstance(t, (int, float)) and now_ts - float(t) <= FLAP_WINDOW_S
    ]
    if frozen_now and not was_frozen:
        episodes.append(now_ts)
    flap_n = len(episodes)

    # Diff history for laggy low-motion median.
    history = [
        float(x)
        for x in (row.get("diff_history") or [])
        if isinstance(x, (int, float))
    ]
    history.append(mean_diff)
    history = history[-DIFF_HISTORY_N:]
    median_diff = sorted(history)[len(history) // 2] if history else mean_diff
    low_motion = len(history) >= max(4, DIFF_HISTORY_N // 2) and median_diff < NEAR_FROZEN_DIFF

    aged_freeze = bool(frozen_now and freeze_age >= limit)
    flap_sick = flap_n >= FLAP_EPISODES_SICK
    motion_proof_needed = bool(row.get("motion_proof_needed"))
    if motion_proof_needed and motion_streak >= MOTION_STREAK_CLEAR:
        motion_proof_needed = False
        # Healthy again — clear storm brake so future freezes can recover.
        row["storm_hold"] = False
        row["recover_count"] = 0
        row["recover_cooldown_until"] = 0
        row["flap_episodes"] = []
        row["flap_episodes_n"] = 0
    awaiting_proof = bool(motion_proof_needed and motion_streak < MOTION_STREAK_CLEAR)

    sick = bool(aged_freeze or flap_sick or low_motion or awaiting_proof)
    cooldown_until = float(row.get("recover_cooldown_until") or 0)
    in_cooldown = now_ts < cooldown_until
    # Restart/recover when sick from freeze/flap/low-motion — not during cooldown
    # or while only waiting for post-recover motion proof.
    needs_recover = bool(
        (aged_freeze or flap_sick or low_motion) and not in_cooldown
    )

    if aged_freeze:
        stuck_reason = f"picture_frozen:{int(freeze_age)}s>={int(limit)}s"
    elif flap_sick:
        stuck_reason = f"freeze_flap:{flap_n}eps/{int(FLAP_WINDOW_S)}s"
    elif low_motion:
        stuck_reason = f"low_motion_median:{median_diff:.1f}<{NEAR_FROZEN_DIFF}"
    elif awaiting_proof:
        stuck_reason = f"awaiting_motion_proof:{motion_streak}/{MOTION_STREAK_CLEAR}"
    else:
        stuck_reason = None

    # Refresh stored prev to this frame for the next tick.
    try:
        prev_path.write_bytes(Path(frame_path).read_bytes())
    except OSError:
        pass

    escalate = int(row.get("recover_count") or 0)
    row.update(
        {
            "last_probe_utc": _now_iso(),
            "last_probe_unix": now_ts,
            "last_frame": str(prev_path),
            "frozen_now": frozen_now,
            "near_frozen": near_frozen,
            "freeze_age_s": round(freeze_age, 1),
            "mean_diff": mean_diff,
            "median_diff": round(median_diff, 2),
            "diff_history": history,
            "method": method,
            "stuck": aged_freeze,
            "sick": sick,
            "flap_episodes": episodes,
            "flap_episodes_n": flap_n,
            "motion_streak": motion_streak,
            "motion_proof_needed": motion_proof_needed,
            "needs_recover": needs_recover,
            "stuck_reason": stuck_reason,
            "frame_freeze_s": limit,
            "capture_fail_streak": 0,
            "last_capture_error": None,
            "in_cooldown": in_cooldown,
            "escalate_level": escalate,
        }
    )
    state.setdefault("instances", {})[instance_id] = row
    _save_state(state, root)

    # Do NOT stamp ui_kind from motion diffs — that fabricated player_* and
    # made guide/search look like a healthy player hold forever.
    try:
        from .heartbeat_fix import update_liveness_timers

        update_liveness_timers(
            instance_id,
            frame_path=str(frame_path),
            frozen_now=frozen_now or sick,
            root=root,
        )
    except Exception:  # noqa: BLE001
        pass

    out = {
        "ok": True,
        "instance_id": instance_id,
        "baseline": False,
        "frozen_now": frozen_now,
        "near_frozen": near_frozen,
        "freeze_age_s": round(freeze_age, 1),
        "frame_freeze_s": limit,
        "needs_recover": needs_recover,
        "sick": sick,
        "flap_episodes": flap_n,
        "motion_streak": motion_streak,
        "motion_proof_needed": motion_proof_needed,
        "median_diff": round(median_diff, 2),
        "in_cooldown": in_cooldown,
        "escalate_level": escalate,
        "stuck_reason": stuck_reason,
        "mean_diff": mean_diff,
        "method": method,
        "frame": str(prev_path),
        "score": score,
        "steps": steps,
        "checked_utc": _now_iso(),
    }
    _emit(
        "desk_freeze_probe",
        instance_id=instance_id,
        ok=True,
        detail=stuck_reason or ("frozen" if frozen_now else "moving"),
        extra={
            "frozen_now": frozen_now,
            "freeze_age_s": round(freeze_age, 1),
            "frame_freeze_s": limit,
            "needs_recover": needs_recover,
            "sick": sick,
            "flap_episodes": flap_n,
            "mean_diff": mean_diff,
            "method": method,
        },
        root=root,
    )
    steps.append(
        {
            "step": "desk_freeze_probe",
            "ok": True,
            "frozen_now": frozen_now,
            "freeze_age_s": round(freeze_age, 1),
            "needs_recover": needs_recover,
            "sick": sick,
            "flap_episodes": flap_n,
            "mean_diff": mean_diff,
        }
    )
    if needs_recover or (sick and aged_freeze):
        _emit(
            "desk_freeze_stuck",
            instance_id=instance_id,
            ok=False,
            detail=stuck_reason or "picture_frozen",
            extra={
                "freeze_age_s": round(freeze_age, 1),
                "frame_freeze_s": limit,
                "mean_diff": mean_diff,
                "flap_episodes": flap_n,
                "method": method,
            },
            root=root,
        )
        steps.append({"step": "desk_freeze_stuck", "ok": False, "reason": stuck_reason})
    out["steps"] = steps
    return out


def run_desk_freeze_gate(
    instance_id: str,
    *,
    root: Path | None = None,
    allow_recover: bool = True,
    frame_path: str | Path | None = None,
) -> dict[str, Any]:
    """Capture (or reuse) a frame, update freeze clocks, optionally recover."""
    root = ensure_data_layout(root)
    steps: list[dict[str, Any]] = []
    shot: dict[str, Any]
    if frame_path and Path(frame_path).is_file():
        shot = {"ok": True, "path": str(frame_path)}
    else:
        shot = capture_freeze_frame(instance_id, root=root)
    if not shot.get("ok"):
        err = str(shot.get("error") or "no_frame")
        # Hung/offline ADB is the same class of fail as a frozen picture — arm
        # a short fail streak then recover (atomic receipts).
        state = _load_state(root)
        row = dict((state.get("instances") or {}).get(instance_id) or {})
        fails = int(row.get("capture_fail_streak") or 0) + 1
        row["capture_fail_streak"] = fails
        row["last_capture_error"] = err
        row["last_probe_utc"] = _now_iso()
        state.setdefault("instances", {})[instance_id] = row
        _save_state(state, root)
        offlineish = any(
            tok in err.lower()
            for tok in ("offline", "not found", "screencap_fail", "device")
        )
        needs = bool(allow_recover and offlineish and fails >= 1)
        _emit(
            "desk_freeze_probe",
            instance_id=instance_id,
            ok=False,
            detail=err,
            extra={"shot": shot, "capture_fail_streak": fails, "needs_recover": needs},
            root=root,
        )
        steps = [{"step": "desk_freeze_probe", "ok": False, "error": err, "capture_fail_streak": fails}]
        recovery = None
        if needs:
            _emit(
                "desk_freeze_stuck",
                instance_id=instance_id,
                ok=False,
                detail=f"capture_dead:{err}",
                extra={"capture_fail_streak": fails},
                root=root,
            )
            steps.append({"step": "desk_freeze_stuck", "ok": False, "reason": f"capture_dead:{err}"})
            try:
                from .heartbeat_fix import fix_instance_if_failing

                recovery = fix_instance_if_failing(instance_id, root=root, force=True)
                _emit(
                    "desk_freeze_fix",
                    instance_id=instance_id,
                    ok=bool(recovery.get("ok")),
                    detail=str(recovery.get("reason") or "capture_dead_recover"),
                    extra={"capture_fail_streak": fails},
                    root=root,
                )
                steps.append(
                    {
                        "step": "desk_freeze_fix",
                        "ok": bool(recovery.get("ok")),
                        "reason": recovery.get("reason"),
                    }
                )
                if recovery.get("ok"):
                    row["capture_fail_streak"] = 0
                    state.setdefault("instances", {})[instance_id] = row
                    _save_state(state, root)
            except Exception as exc:  # noqa: BLE001
                recovery = {"ok": False, "error": str(exc)}
                steps.append({"step": "desk_freeze_fix", "ok": False, "error": str(exc)})
        return {
            "ok": False,
            "instance_id": instance_id,
            "error": err,
            "needs_recover": needs,
            "frozen_now": True,
            "stuck_reason": f"capture_dead:{err}" if needs else None,
            "capture_fail_streak": fails,
            "recovery": recovery,
            "steps": steps,
            "checked_utc": _now_iso(),
        }

    compared = compare_to_prev(instance_id, Path(str(shot["path"])), root=root)
    steps.extend(list(compared.get("steps") or []))
    recovery = None
    if compared.get("needs_recover") and allow_recover:
        try:
            from .heartbeat_fix import fix_instance_if_failing

            recovery = fix_instance_if_failing(instance_id, root=root, force=True)
            ok = bool(recovery.get("ok"))
            _emit(
                "desk_freeze_fix",
                instance_id=instance_id,
                ok=ok,
                detail=str(recovery.get("reason") or "freeze_recover"),
                extra={
                    "stuck_reason": compared.get("stuck_reason"),
                    "freeze_age_s": compared.get("freeze_age_s"),
                    "fix_steps": [
                        s.get("step")
                        for s in (recovery.get("steps") or [])
                        if isinstance(s, dict)
                    ][:12],
                },
                root=root,
            )
            steps.append(
                {
                    "step": "desk_freeze_fix",
                    "ok": ok,
                    "reason": recovery.get("reason"),
                }
            )
            # Re-baseline + require sustained motion; keep flap history.
            if ok:
                clear_freeze_baseline(instance_id, root=root)
        except Exception as exc:  # noqa: BLE001
            recovery = {"ok": False, "error": str(exc)}
            _emit(
                "desk_freeze_fix",
                instance_id=instance_id,
                ok=False,
                detail=str(exc),
                root=root,
            )
            steps.append({"step": "desk_freeze_fix", "ok": False, "error": str(exc)})
    elif compared.get("needs_recover") and not allow_recover:
        steps.append({"step": "desk_freeze_fix_skipped", "reason": "recover_budget_or_gate"})
        _emit(
            "desk_freeze_fix",
            instance_id=instance_id,
            ok=False,
            detail="recover_skipped",
            extra={"stuck_reason": compared.get("stuck_reason")},
            root=root,
        )

    return {
        **compared,
        "shot": shot,
        "recovery": recovery,
        "steps": steps,
    }
