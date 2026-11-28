"""Live-capture safety nets: requeue, page, booking tape, TNF hold lift.

Atomic farm_run / notify events for the TNF-class blind spots (guide fail
terminal, silent notify, hold blackout, picture≠tape).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

GUIDE_OPEN_MAX_ATTEMPTS = 3
# Detached start never claimed lock / dump-circuit locals: one bounded requeue,
# not endless mid-window audit_live_window_failed pages.
START_CLAIM_MAX_ATTEMPTS = 1
# Dual-capture + desk ADB load routinely stretches still intervals past 90s
# while the take is healthy (holder alive). Page only after a long stall.
BOOKING_STILL_MAX_AGE_S = 300.0
BOOKING_STILL_PAGE_AGE_S = 600.0
# New takes need time for first stills — paging at second 0 was a false email.
BOOKING_TAPE_GRACE_S = 180.0
BOOKING_IDENTITY_GRACE_S = 180.0
BOOKING_TAPE_STRIKES_TO_PAGE = 3
GUIDE_STALE_HORIZON_H = 6.0
PROVE_OPEN_LEAD_MIN = 35.0
PROVE_OPEN_TRAIL_MIN = 5.0
SHORTCUT_FRESH_DAYS = 6.0
ON_AIR_FALLBACK_MINUTES = 120.0
# Sports card OCR often lacks the network name; treat these as on-channel.
_SPORTS_BLOB_MARKERS = (
    "COLLEGE FOOTBALL",
    "FOOTBALL",
    "CFB",
    "NFL",
    "NBA",
    "NHL",
    "MLB",
    "MARCH MADNESS",
)
_SPORTS_BOOKING_PREFIXES = (
    "ESPN",
    "ESPN2",
    "ESPNU",
    "CFB",
    "TNF",
    "MNF",
    "NFL",
    "NBA",
    "NHL",
    "ABC",
    "FOX",
    "CBS",
    "NBC",
    "ACC",
    "SEC",
    "BIG",
)
# Parent window (start→start+minutes) may outlive a child attempt. Cap requeues
# so a permanently broken dump does not thrash forever.
MAX_PARENT_WINDOW_REQUEUES = 6
# Dump-circuit / empty-hierarchy flakes get a tighter parent cap — resetting
# guide_open_attempts on each parent requeue otherwise respawns forever.
MAX_PARENT_DUMP_REQUEUES = 2
_CHILD_FAIL_MARKERS = (
    "dump_circuit",
    "dump_dead",
    "dump_not_ready",
    "guide_open",
    "host_ram_starved",
    "uiautomator",
    "empty_hierarchy",
    "timeout",
)
_DUMP_FLAKE_MARKERS = (
    "dump_circuit",
    "dump_dead",
    "dump_not_ready",
    "empty_hierarchy",
    "guide_open_adb_flake",
    "uiautomator",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _parse_when(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def job_in_capture_window(
    job: dict[str, Any],
    *,
    now: datetime | None = None,
    grace_after_min: float = 30.0,
) -> bool:
    """True while the scheduled take window is still open (start → start+minutes+grace)."""
    start = _parse_when(str(job.get("start_utc") or ""))
    if start is None:
        return False
    now = now or _now()
    mins = float(job.get("minutes") or 0.0)
    end = start + timedelta(minutes=mins + float(grace_after_min))
    return start - timedelta(minutes=15) <= now <= end


def _child_attempt_failed(job: dict[str, Any]) -> bool:
    """True when the child take ended for an open/dump/RAM reason (parent still owed)."""
    blob = " ".join(
        str(job.get(k) or "")
        for k in ("last_error", "closed_reason", "close_note", "requeue_reason", "prior_last_error")
    ).lower()
    return any(m in blob for m in _CHILD_FAIL_MARKERS)


def _child_dump_flake(job: dict[str, Any]) -> bool:
    """True when the child died on dump-circuit / empty hierarchy (not a content miss)."""
    blob = " ".join(
        str(job.get(k) or "")
        for k in (
            "last_error",
            "prior_last_error",
            "closed_reason",
            "close_note",
            "requeue_reason",
        )
    ).lower()
    place = ""
    go = job.get("guide_open") if isinstance(job.get("guide_open"), dict) else {}
    place = str(go.get("place") or go.get("final_place") or "").lower()
    blob = f"{blob} {place}"
    return any(m in blob for m in _DUMP_FLAKE_MARKERS)


def _instance_has_live_tape(
    instance_id: str,
    *,
    root: Path | None = None,
    job_id: str | None = None,
    session_id: str | None = None,
) -> bool:
    """True when a capture lock on this instance looks alive (parent satisfied)."""
    try:
        from .locks import get_lock

        lock = get_lock("streamers", instance_id, root=root)
    except Exception:
        return False
    if not lock:
        return False
    if job_id and str(lock.get("job_id") or "") not in {"", str(job_id)}:
        # Another job owns the box — parent of *this* job is not satisfied, but
        # do not steal; run-due will see busy.
        return True
    if session_id:
        sid = str(lock.get("session_id") or "")
        if sid and sid != str(session_id) and not sid.startswith("starting_"):
            return True
    return True


def reconcile_stuck_running_starts(
    data: dict[str, Any],
    *,
    root: Path | None = None,
    now: datetime | None = None,
    stale_after_min: float = 3.0,
    backoff_min: float = 10.0,
    max_per_tick: int = 4,
) -> list[dict[str, Any]]:
    """Running/started with no real session past start TTL → unlock + backoff.

    Desk used to leave ``status=running`` + ``starting_*`` lock after guide fail,
    so run-due never retried and P0 looked forever busy. Immediate requeue without
    backoff caused ADB contention storms — now wait ``backoff_min`` before retry.
    """
    root = ensure_data_layout(root)
    now = now or _now()
    actions: list[dict[str, Any]] = []
    try:
        from .locks import get_lock, release
    except Exception:
        get_lock = None  # type: ignore
        release = None  # type: ignore
    try:
        from .open_mutex import release_open
    except Exception:
        release_open = None  # type: ignore
    for job in data.get("jobs") or []:
        if len(actions) >= max_per_tick:
            break
        status = str(job.get("status") or "")
        if status not in {"running", "started"}:
            continue
        if not job_in_capture_window(job, now=now):
            continue
        sid = str(job.get("session_id") or "")
        if sid and not sid.startswith("starting_"):
            continue
        started = _parse_when(str(job.get("started_utc") or ""))
        age_min = (
            (now - started).total_seconds() / 60.0 if started is not None else 999.0
        )
        err = str(job.get("last_error") or "")
        failed_open = _child_attempt_failed(job) or (
            "guide" in err.lower() or "dump" in err.lower() or "search" in err.lower()
        )
        if age_min < float(stale_after_min) and not failed_open:
            continue
        if age_min < 1.5 and not failed_open:
            continue
        jid = str(job.get("job_id") or "")
        iid = str(job.get("instance_id") or "Nougat32")
        parent_n = int(job.get("parent_requeue_count") or 0)
        if parent_n >= MAX_PARENT_WINDOW_REQUEUES:
            continue
        next_try = now + timedelta(minutes=float(backoff_min))
        job["status"] = "scheduled"
        job["started_utc"] = None
        job["session_id"] = None
        job["failed_utc"] = None
        job["completed_utc"] = None
        job["prior_last_error"] = job.get("last_error") or "start_timeout"
        job["last_error"] = f"start_timeout after {age_min:.0f}m with no tape"
        job["guide_open_attempts"] = int(job.get("guide_open_attempts") or 0)
        job["parent_requeue_count"] = parent_n + 1
        job["requeue_reason"] = "start_timeout"
        job["next_attempt_utc"] = next_try.isoformat()
        job["last_requeue_utc"] = _now_iso()
        if release is not None and get_lock is not None:
            try:
                lock = get_lock("streamers", iid, root=root)
                lock_sid = str((lock or {}).get("session_id") or "")
                lock_job = str((lock or {}).get("job_id") or "")
                if lock and (
                    lock_job == jid
                    or lock_sid.startswith("starting_")
                    or lock_sid == f"starting_{jid}"
                ):
                    release("streamers", iid, root=root)
            except Exception:
                pass
        if release_open is not None:
            try:
                release_open(iid, job_id=jid, root=root)
            except Exception:
                pass
        actions.append(
            {
                "job_id": jid,
                "action": "requeue_backoff",
                "why": "start_timeout",
                "age_min": round(age_min, 1),
                "backoff_min": float(backoff_min),
                "next_attempt_utc": job["next_attempt_utc"],
                "prior_error": err[:160] or None,
                "label": job.get("label"),
                "instance_id": iid,
            }
        )
        _emit(
            "stuck_running_requeue",
            detail=(
                f"{job.get('label') or jid} start_timeout age={age_min:.0f}m "
                f"backoff={backoff_min:.0f}m"
            ),
            ok=True,
            job_id=jid or None,
            instance_id=iid,
            extra=actions[-1],
            root=root,
        )
        try:
            _notify(
                "guide_open_failed",
                detail=(
                    f"{job.get('label') or jid} start_timeout age={age_min:.0f}m "
                    f"— unlocked; next try {job['next_attempt_utc']}"
                ),
                dedupe_key=jid or str(job.get("label") or iid),
                root=root,
            )
        except Exception:
            pass
    return actions


def reconcile_orphan_starting_locks(
    *,
    root: Path | None = None,
    now: datetime | None = None,
    stale_after_min: float = 3.0,
) -> list[dict[str, Any]]:
    """Release ``starting_*`` locks with no live tape past start TTL."""
    root = ensure_data_layout(root)
    now = now or _now()
    actions: list[dict[str, Any]] = []
    try:
        from .locks import _load, release
    except Exception:
        return actions
    try:
        data = _load(root)
    except Exception:
        return actions
    locks = (data.get("locks") or {}) if isinstance(data, dict) else {}
    for key, row in list(locks.items()):
        if not isinstance(row, dict):
            continue
        sid = str(row.get("session_id") or "")
        if not sid.startswith("starting_"):
            continue
        acquired = _parse_when(str(row.get("acquired_utc") or row.get("updated_utc") or ""))
        age_min = (
            (now - acquired).total_seconds() / 60.0 if acquired is not None else 999.0
        )
        if age_min < float(stale_after_min):
            continue
        # key like streamers:Nougat32_1
        parts = str(key).split(":", 1)
        kind = parts[0] if parts else "streamers"
        iid = parts[1] if len(parts) > 1 else str(row.get("resource_id") or "")
        try:
            release(kind, iid, root=root)
        except Exception as exc:  # noqa: BLE001
            actions.append({"ok": False, "key": key, "error": str(exc)})
            continue
        try:
            from .open_mutex import release_open

            release_open(iid, job_id=str(row.get("job_id") or "") or None, root=root)
        except Exception:
            pass
        actions.append(
            {
                "ok": True,
                "key": key,
                "action": "release_orphan_starting",
                "age_min": round(age_min, 1),
                "job_id": row.get("job_id"),
                "session_id": sid,
            }
        )
        _emit(
            "orphan_starting_released",
            detail=f"{key} age={age_min:.0f}m",
            ok=True,
            job_id=str(row.get("job_id") or "") or None,
            instance_id=iid,
            extra=actions[-1],
            root=root,
        )
    return actions


def reconcile_owed_parent_windows(
    data: dict[str, Any],
    *,
    root: Path | None = None,
    now: datetime | None = None,
    max_per_tick: int = 4,
) -> list[dict[str, Any]]:
    """Parent window still open + child closed without live tape → reschedule child.

    Parent = ``start_utc`` → ``start+minutes`` (+grace). Child = one capture job
    attempt. ``completed``/``failed`` must not end the parent while the window is
    still owed and nothing is taping.
    """
    root = ensure_data_layout(root)
    now = now or _now()
    actions: list[dict[str, Any]] = []
    for job in data.get("jobs") or []:
        if len(actions) >= max_per_tick:
            break
        status = str(job.get("status") or "")
        if status not in {"completed", "failed"}:
            continue
        if not job_in_capture_window(job, now=now):
            continue
        jid = str(job.get("job_id") or "")
        iid = str(job.get("instance_id") or "Nougat32")
        parent_n = int(job.get("parent_requeue_count") or 0)
        if parent_n >= MAX_PARENT_WINDOW_REQUEUES:
            continue
        if _instance_has_live_tape(
            iid,
            root=root,
            job_id=jid or None,
            session_id=str(job.get("session_id") or "") or None,
        ):
            continue
        # Completed with healthy close and no failure marker → only requeue when
        # the box is idle mid-window (child stopped early; parent still owed).
        failed_child = _child_attempt_failed(job) or status == "failed"
        early_idle_complete = status == "completed" and not failed_child
        if not failed_child and not early_idle_complete:
            continue
        dump_flake = failed_child and _child_dump_flake(job)
        if dump_flake and parent_n >= MAX_PARENT_DUMP_REQUEUES:
            # Leave terminal failed — do not reset guide_open_attempts again.
            continue
        if dump_flake and parent_n >= 1:
            # ADB healthy again → dump flake was the storm, not an owed parent.
            try:
                from .instances import get_instance
                from .ui_dump import circuit_is_open

                if not circuit_is_open(get_instance(iid, root), root):
                    continue
            except Exception:
                pass
        if early_idle_complete:
            # Require meaningful remaining window so we do not reopen after a
            # full-length take that remediated a few minutes early.
            start = _parse_when(str(job.get("start_utc") or ""))
            mins = float(job.get("minutes") or 0.0)
            if start is None:
                continue
            remaining = (start + timedelta(minutes=mins) - now).total_seconds() / 60.0
            if remaining < 45.0:
                continue
        why = (
            "parent_window_owed_child_failed"
            if failed_child
            else "parent_window_owed_idle_complete"
        )
        job["status"] = "scheduled"
        job["failed_utc"] = None
        job["completed_utc"] = None
        job["closed_reason"] = None
        job["closed_utc"] = None
        job["started_utc"] = None
        job["session_id"] = None
        job["guide_open_attempts"] = 0
        job["parent_requeue_count"] = parent_n + 1
        job["requeue_reason"] = why
        job["last_requeue_utc"] = _now_iso()
        if failed_child:
            # Keep last_error for forensics; clear so run-due does not look terminal.
            job["prior_last_error"] = job.get("last_error")
            job["last_error"] = None
        actions.append(
            {
                "job_id": jid,
                "action": "requeue_scheduled",
                "why": why,
                "parent_requeue_count": parent_n + 1,
                "label": job.get("label"),
                "instance_id": iid,
                "prior_status": status,
            }
        )
        _emit(
            "parent_window_requeue",
            detail=f"{job.get('label') or jid} {why} n={parent_n + 1}",
            ok=True,
            job_id=jid or None,
            instance_id=iid,
            extra=actions[-1],
            root=root,
        )
    return actions


def _emit(event: str, **kwargs: Any) -> None:
    try:
        from .farm_ops import emit

        emit(event, **kwargs)
    except Exception:
        pass


def _notify(event: str, *, detail: str, dedupe_key: str, root: Path | None = None) -> dict[str, Any]:
    try:
        from .notify import notify

        return notify(event, detail=detail, dedupe_key=dedupe_key, root=root)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "event": event}


def sync_job_guide_from_shortcut(
    job: dict[str, Any],
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Rewrite job.guide from the live shortcut when they diverge (sports/events)."""
    sid = str(job.get("shortcut_id") or job.get("channel_id") or "")
    out: dict[str, Any] = {"ok": True, "synced": False, "shortcut_id": sid or None}
    if not sid:
        return out
    try:
        from .streamers_open import get_shortcut

        sc = get_shortcut(sid, root)
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = str(exc)
        return out
    if str(sc.get("kind") or "") not in {"sports", "event", ""} and "TNF" not in sid.upper():
        # Still sync TNF_* and sports; skip pure linear nav shortcuts.
        if str((sc.get("open") or {}).get("method") or "") == "section_route":
            out["skipped"] = "section_route"
            return out
    guide = dict(job.get("guide") or {})
    sq = str(sc.get("search_query") or "").strip()
    title = str(sc.get("channel_title_match") or sc.get("channel_title") or "").strip()
    prev_q = str(guide.get("search_query") or "").strip()
    prev_t = str(guide.get("channel_title") or "").strip()
    if not sq:
        out["skipped"] = "shortcut_missing_query"
        return out
    changed = prev_q.lower() != sq.lower() or (title and prev_t.lower() != title.lower())
    if not changed:
        out["synced"] = False
        out["search_query"] = sq
        return out
    guide["search_query"] = sq
    if title:
        guide["channel_title"] = title
        guide["channel_title_match"] = title
    if sc.get("channel_number") is not None:
        guide["channel_number"] = sc.get("channel_number")
    try:
        from .streamers_open import parent_group_for_shortcut

        parent = parent_group_for_shortcut(sid, sc, root)
    except Exception:  # noqa: BLE001
        parent = None
    if parent:
        guide["group"] = parent
    elif sc.get("group"):
        guide["group"] = sc.get("group")
    guide["source"] = guide.get("source") or "shortcut_sync"
    guide["synced_from_shortcut_utc"] = _now_iso()
    guide["previous_search_query"] = prev_q or None
    guide["previous_channel_title"] = prev_t or None
    job["guide"] = guide
    out.update(
        {
            "synced": True,
            "search_query": sq,
            "channel_title": title or None,
            "previous_search_query": prev_q or None,
            "previous_channel_title": prev_t or None,
        }
    )
    _emit(
        "sports_guide_sync",
        detail=f"{sid}:{prev_q}->{sq}",
        job_id=str(job.get("job_id") or "") or None,
        ok=True,
        extra=out,
        root=root,
    )
    return out


def page_sports_guide_stale(
    job: dict[str, Any],
    *,
    root: Path | None = None,
) -> dict[str, Any] | None:
    """Page when job.guide query disagrees with shortcut inside the pre-start horizon."""
    start = _parse_when(str(job.get("start_utc") or ""))
    if start is None:
        return None
    now = _now()
    if not (start - timedelta(hours=GUIDE_STALE_HORIZON_H) <= now <= start + timedelta(hours=1)):
        return None
    sid = str(job.get("shortcut_id") or job.get("channel_id") or "")
    if not sid:
        return None
    try:
        from .streamers_open import get_shortcut

        sc = get_shortcut(sid, root)
    except Exception:
        return None
    sq = str(sc.get("search_query") or "").strip()
    gq = str((job.get("guide") or {}).get("search_query") or "").strip()
    if not sq or not gq or sq.lower() == gq.lower():
        return None
    jid = str(job.get("job_id") or sid)
    detail = (
        f"{job.get('label') or sid} job={jid} guide_query={gq!r} "
        f"shortcut_query={sq!r} start={job.get('start_utc')}"
    )
    n = _notify("sports_guide_stale", detail=detail, dedupe_key=jid, root=root)
    _emit(
        "sports_guide_stale",
        detail=detail,
        job_id=jid,
        ok=False,
        extra={"guide_query": gq, "shortcut_query": sq, "notify": n},
        root=root,
    )
    return n


def release_job_starting_lock(
    job: dict[str, Any],
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Drop ``starting_<job>`` so the seat is not wedged after a claim timeout."""
    root = ensure_data_layout(root)
    jid = str(job.get("job_id") or "")
    iid = str(job.get("instance_id") or "")
    kind = str(job.get("source_kind") or "streamers")
    out: dict[str, Any] = {"ok": False, "job_id": jid, "instance_id": iid}
    if not iid:
        return {**out, "error": "no_instance_id"}
    try:
        from .locks import get_lock, release

        lock = get_lock(kind, iid, root=root)
        sid = str((lock or {}).get("session_id") or "")
        if jid and sid == f"starting_{jid}":
            release(kind, iid, root=root)
            out["ok"] = True
            out["released"] = sid
        elif sid.startswith("starting_"):
            # Orphan starting from this seat — reclaim even if job_id drifted.
            release(kind, iid, root=root)
            out["ok"] = True
            out["released"] = sid
            out["note"] = "released_other_starting"
        else:
            out["ok"] = True
            out["skipped"] = True
            out["session_id"] = sid or None
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)
    return out


def handle_start_claim_failure(
    job: dict[str, Any],
    *,
    err: str,
    guide_open: dict[str, Any] | None = None,
    root: Path | None = None,
    max_attempts: int = START_CLAIM_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Release starting_ orphan; one requeue for claim/dump thrash; no live_window page storm.

    Returns {terminal: bool, status, attempts, notify, next_action}.
    """
    root = ensure_data_layout(root)
    released = release_job_starting_lock(job, root=root)
    attempts = int(job.get("guide_open_attempts") or 0) + 1
    job["guide_open_attempts"] = attempts
    job["last_error"] = err
    in_window = job_in_capture_window(job)
    jid = str(job.get("job_id") or "")
    label = str(job.get("label") or job.get("channel_id") or jid)
    detail = (
        f"{label} job={jid} attempt={attempts}/{max_attempts} "
        f"start_claim_failed error={err} released={released.get('released')}"
    )
    # Soft — start-claim / dump thrash is machine-healable; tape_gap pages darkness.
    notify_row: dict[str, Any] = {
        "ok": True,
        "skipped": True,
        "reason": "start_claim_soft",
        "event": "audit_live_window_failed",
    }
    _emit(
        "start_claim_soft",
        detail=detail,
        job_id=jid or None,
        instance_id=str(job.get("instance_id") or "") or None,
        ok=True,
        extra={"released": released, "error": err},
        root=root,
    )
    if in_window and attempts <= max_attempts:
        job["status"] = "scheduled"
        job["failed_utc"] = None
        job["started_utc"] = None
        job["next_attempt_utc"] = (_now() + timedelta(minutes=5)).isoformat()
        job["last_requeue_utc"] = _now_iso()
        job["requeue_reason"] = "start_claim_failed"
        out = {
            "terminal": False,
            "status": "scheduled",
            "attempts": attempts,
            "next_action": "requeue",
            "next_attempt_utc": job["next_attempt_utc"],
            "notify": notify_row,
            "released": released,
            "error": err,
        }
        _emit(
            "job_requeued",
            detail=detail,
            job_id=jid or None,
            instance_id=str(job.get("instance_id") or "") or None,
            ok=True,
            extra=out,
            root=root,
        )
        return out

    job["status"] = "failed"
    job["failed_utc"] = _now_iso()
    job["closed_reason"] = "start_claim_failed_terminal"
    on_air = None
    if in_window:
        on_air = start_on_air_after_terminal_fail(job, root=root)
    out = {
        "terminal": True,
        "status": "failed",
        "attempts": attempts,
        "next_action": "on_air" if (on_air or {}).get("ok") else "terminal",
        "notify": notify_row,
        "on_air": on_air,
        "released": released,
        "error": err,
    }
    _emit(
        "job_fail_terminal",
        detail=detail,
        job_id=jid or None,
        instance_id=str(job.get("instance_id") or "") or None,
        ok=False,
        extra=out,
        root=root,
    )
    return out


def handle_guide_open_failure(
    job: dict[str, Any],
    *,
    err: str,
    guide_open: dict[str, Any] | None = None,
    root: Path | None = None,
    max_attempts: int = GUIDE_OPEN_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Requeue guide-open fails inside the capture window; else terminal fail + page.

    Returns {terminal: bool, status, attempts, notify, next_action}.
    """
    attempts = int(job.get("guide_open_attempts") or 0) + 1
    job["guide_open_attempts"] = attempts
    job["last_error"] = err
    go = guide_open if isinstance(guide_open, dict) else (job.get("guide_open") or {})
    in_window = job_in_capture_window(job)
    jid = str(job.get("job_id") or "")
    label = str(job.get("label") or job.get("channel_id") or jid)
    # Prefer actual open query over frozen guide (TNF night logged Commanders wrongly).
    used_q = go.get("query") or (job.get("guide") or {}).get("search_query")
    place = go.get("place") or go.get("final_place")
    hang_receipt = go.get("hang_receipt") if isinstance(go.get("hang_receipt"), dict) else None
    open_id = go.get("open_id") or (hang_receipt or {}).get("open_id")
    # Dump-dead opens must carry an adb_hang_classified receipt.
    if (
        not hang_receipt
        and (
            "dump" in str(err).lower()
            or str(place or "") in {"dump_dead", "dump_circuit_open"}
            or "dump_circuit" in str(err).lower()
        )
    ):
        try:
            from .adb_hang_classify import (
                build_hang_receipt,
                ensure_attributed_or_page_unattributed,
                page_hang_class,
            )
            from .instances import get_instance

            iid = str(job.get("instance_id") or "Nougat32")
            hang_receipt = build_hang_receipt(
                get_instance(iid, root),
                root=root,
                dump_reason=str(place or err),
                dump_error=str(err),
                open_id=str(open_id) if open_id else None,
                caller="handle_guide_open_failure",
            )
            open_id = hang_receipt.get("open_id")
            page_hang_class(
                hang_receipt,
                root=root,
                context=f"guide_open_failed job={jid}",
            )
        except Exception as exc:  # noqa: BLE001
            try:
                from .adb_hang_classify import ensure_attributed_or_page_unattributed

                ensure_attributed_or_page_unattributed(
                    receipt=None,
                    instance_id=str(job.get("instance_id") or ""),
                    open_id=str(open_id) if open_id else None,
                    root=root,
                    context=f"guide_open_failed:{exc}",
                )
            except Exception:
                pass
    elif hang_receipt and hang_receipt.get("attributed"):
        # Already classified on dump_ready — keep open_id on the job path.
        open_id = open_id or hang_receipt.get("open_id")
    hang_class = (hang_receipt or {}).get("class")
    detail = (
        f"{label} job={jid} attempt={attempts}/{max_attempts} "
        f"error={err} query_used={used_q!r} "
        f"guide_query={(job.get('guide') or {}).get('search_query')!r} "
        f"selected={go.get('selected_title')!r} place={place}"
        + (f" hang={hang_class} open_id={open_id}" if hang_class else "")
    )
    # Dump-circuit / contended ADB is not a failed open — never page it.
    err_l = str(err or "").lower()
    place_l = str(place or "").lower()
    dump_flake = (
        "dump_circuit" in err_l
        or err_l in {"dump_dead", "dump_circuit_open"}
        or place_l in {"dump_dead", "dump_circuit_open"}
        or str(hang_class or "") in {
            "adb_contended",
            "empty_hierarchy",
            "dump_flake",
            "uiautomator_hang",
            "soft_empty",
        }
    )
    notify_row: dict[str, Any]
    if dump_flake:
        notify_row = {
            "ok": True,
            "skipped": True,
            "reason": "guide_open_adb_flake",
            "event": "guide_open_failed",
        }
        _emit(
            "guide_open_adb_flake",
            detail=detail,
            job_id=jid or None,
            instance_id=str(job.get("instance_id") or "") or None,
            ok=True,
            extra={"hang_class": hang_class, "place": place, "error": err},
            root=root,
        )
    else:
        notify_row = _notify(
            "guide_open_failed", detail=detail, dedupe_key=jid or label, root=root
        )
    if hang_class:
        job["last_hang_class"] = hang_class
        job["last_open_id"] = open_id

    if in_window and attempts < max_attempts:
        # Contended / dump-flake: long backoff so we don't storm dumps/pages.
        backoff = 10 if dump_flake or str(hang_class or "") == "adb_contended" else 2
        job["status"] = "scheduled"
        job["failed_utc"] = None
        job["next_attempt_utc"] = (_now() + timedelta(minutes=backoff)).isoformat()
        job["last_requeue_utc"] = _now_iso()
        job["requeue_reason"] = "guide_open_adb_flake" if dump_flake else "guide_open_failed"
        out = {
            "terminal": False,
            "status": "scheduled",
            "attempts": attempts,
            "next_action": "requeue",
            "next_attempt_utc": job["next_attempt_utc"],
            "notify": notify_row,
            "search_query_used": used_q,
            "error": err,
        }
        _emit(
            "job_requeued",
            detail=detail,
            job_id=jid or None,
            instance_id=str(job.get("instance_id") or "") or None,
            ok=True,
            extra=out,
            root=root,
        )
        return out

    job["status"] = "failed"
    job["failed_utc"] = _now_iso()
    job["closed_reason"] = "guide_open_failed_terminal"
    on_air = None
    if in_window:
        on_air = start_on_air_after_terminal_fail(job, root=root)
    out = {
        "terminal": True,
        "status": "failed",
        "attempts": attempts,
        "next_action": "on_air" if (on_air or {}).get("ok") else "terminal",
        "notify": notify_row,
        "on_air": on_air,
        "search_query_used": used_q,
        "error": err,
    }
    _emit(
        "job_fail_terminal",
        detail=detail,
        job_id=jid or None,
        instance_id=str(job.get("instance_id") or "") or None,
        ok=False,
        extra=out,
        root=root,
    )
    return out


def start_on_air_after_terminal_fail(
    job: dict[str, Any],
    *,
    root: Path | None = None,
    minutes: float | None = None,
) -> dict[str, Any]:
    """After named open dies: tape only if picture is on-air (never EPG slate).

    Uses ``ON_AIR_CONTINUE`` label but still runs the off-air gate. Refuses
    orphan named-channel punches (those need a fresh open receipt).
    """
    iid = str(job.get("instance_id") or "Nougat32")
    mins = float(minutes if minutes is not None else ON_AIR_FALLBACK_MINUTES)
    # Remaining window, capped.
    start = _parse_when(str(job.get("start_utc") or ""))
    if start is not None:
        end = start + timedelta(minutes=float(job.get("minutes") or mins))
        left = max(15.0, (end - _now()).total_seconds() / 60.0)
        mins = min(mins, left)
    # Do not stack ON_AIR under host RAM starvation — that is the thrash source.
    try:
        from .farm_resources import MIN_FREE_GB_FOR_RECORD, memory_snapshot

        mem = memory_snapshot()
        avail = float(mem.get("avail_gb") or 0)
        if mem.get("ok") and avail < float(MIN_FREE_GB_FOR_RECORD):
            try:
                from .reclaim_capture_ram import execute_reclaim

                reclaim = execute_reclaim(root=root, aggressive=True, dry_run=False)
                avail = float((reclaim.get("after") or {}).get("avail_gb") or avail)
            except Exception as reclaim_exc:  # noqa: BLE001
                reclaim = {"ok": False, "error": str(reclaim_exc)}
            if avail < float(MIN_FREE_GB_FOR_RECORD):
                rec = {
                    "ok": False,
                    "error": "host_ram_starved",
                    "avail_gb": avail,
                    "floor_gb": MIN_FREE_GB_FOR_RECORD,
                    "reclaim": {
                        "killed_n": reclaim.get("killed_n"),
                        "delta_avail_gb": reclaim.get("delta_avail_gb"),
                    },
                }
                detail = (
                    f"{job.get('label') or job.get('channel_id')} terminal open fail → "
                    f"refused ON_AIR on {iid}: host_ram_starved avail={avail}"
                )
                _emit(
                    "on_air_refused_ram",
                    detail=detail,
                    job_id=str(job.get("job_id") or "") or None,
                    instance_id=iid,
                    ok=False,
                    extra=rec,
                    root=root,
                )
                return rec
    except Exception:
        pass
    try:
        from .farm_loop import start_on_air_record
        from .off_air_gate import probe_instance_off_air

        probe = probe_instance_off_air(iid, root=root, take_frame=True)
        if probe.get("off_air"):
            rec = {
                "ok": False,
                "error": "off_air_slate",
                "why": probe.get("why"),
                "probe": probe,
            }
        else:
            rec = start_on_air_record(
                instance_id=iid,
                channel_id="ON_AIR_CONTINUE",
                minutes=mins,
                root=root,
                detach=True,
                skip_off_air_gate=True,  # already probed above
            )
    except Exception as exc:  # noqa: BLE001
        rec = {"ok": False, "error": str(exc)}
    detail = (
        f"{job.get('label') or job.get('channel_id')} terminal open fail → "
        f"ON_AIR_CONTINUE on {iid} for {mins:.0f}m ok={rec.get('ok')} "
        f"err={rec.get('error')}"
    )
    n = None
    if not rec.get("ok"):
        # Soft: filler/named audio already live on this seat — tape is not dark.
        filler_live = False
        try:
            from .farm_loop import lock_audio_still_capturing
            from .locks import get_lock

            lock = get_lock("streamers", iid, root=root)
            sid = str((lock or {}).get("session_id") or "")
            audio = lock_audio_still_capturing(lock, root)
            if audio.get("capturing") and sid and not sid.startswith("starting_"):
                filler_live = True
        except Exception:
            filler_live = False
        if filler_live:
            n = {
                "ok": True,
                "skipped": True,
                "reason": "filler_audio_live",
                "event": "record_off_live_sports",
            }
        else:
            n = _notify(
                "record_off_live_sports",
                detail=detail,
                dedupe_key=f"onair:{job.get('job_id') or iid}",
                root=root,
            )
    _emit(
        "on_air_after_terminal_fail",
        detail=detail,
        job_id=str(job.get("job_id") or "") or None,
        instance_id=iid,
        ok=bool(rec.get("ok")),
        extra={"record": rec, "notify": n, "minutes": mins},
        root=root,
    )
    return {"ok": bool(rec.get("ok")), "record": rec, "notify": n, "minutes": mins}


def tnf_schedule_owns_instance(*, root: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    """True only while a TNF_PRIME job is still expected to capture (not terminal)."""
    from .tnf_thursday import CHANNEL_ID, tnf_hold_active

    hold = tnf_hold_active(now)
    out: dict[str, Any] = {
        "calendar_hold": bool(hold.get("active")),
        "owns": False,
        "why": hold.get("why"),
    }
    if not hold.get("active"):
        return out
    try:
        from .scheduler import list_jobs
    except Exception as exc:  # noqa: BLE001
        # Fail closed: keep hold if we cannot read jobs (old behavior).
        out["owns"] = True
        out["error"] = str(exc)
        out["why"] = "tnf_hold_jobs_unreadable"
        return out
    now = now or _now()
    active_statuses = {"scheduled", "due", "running", "starting", "started"}
    for job in list_jobs(root):
        if str(job.get("channel_id") or job.get("shortcut_id") or "").upper() != CHANNEL_ID:
            continue
        if str(job.get("status") or "") not in active_statuses:
            continue
        if job_in_capture_window(job, now=now):
            out["owns"] = True
            out["job_id"] = job.get("job_id")
            out["job_status"] = job.get("status")
            out["why"] = f"TNF job {job.get('job_id')} status={job.get('status')}"
            return out
    out["owns"] = False
    out["why"] = "tnf_calendar_hold_but_no_active_TNF_job"
    return out


def maybe_lift_tnf_hold_and_page(*, root: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    """If calendar TNF hold is on but no active TNF job, page and allow ON_AIR."""
    state = tnf_schedule_owns_instance(root=root, now=now)
    if not state.get("calendar_hold"):
        return {**state, "lifted": False, "do_record_allowed": True}
    if state.get("owns"):
        return {**state, "lifted": False, "do_record_allowed": False}
    detail = (
        f"TNF calendar hold active but no scheduled/started TNF_PRIME job "
        f"({state.get('why')}). Lifting record block so ON_AIR can tape live picture."
    )
    n = _notify("tnf_hold_lifted_after_fail", detail=detail, dedupe_key="tnf_hold", root=root)
    # Also page record_off if we are about to leave sports without tape — desk/farm
    # will start ON_AIR; this pages the blackout that already happened.
    n2 = _notify(
        "record_off_live_sports",
        detail=detail,
        dedupe_key="live",
        root=root,
    )
    _emit(
        "tnf_hold_lifted_after_fail",
        detail=detail,
        ok=True,
        extra={"notify": n, "record_off_notify": n2, **state},
        root=root,
    )
    return {
        **state,
        "lifted": True,
        "do_record_allowed": True,
        "notify": n,
        "record_off_notify": n2,
    }


def _session_still_age_s(session_id: str, root: Path | None = None) -> float | None:
    """Seconds since newest still, or None when none exist yet (warming up)."""
    root = ensure_data_layout(root)
    d = root / "authorized_sources" / session_id / "stills"
    if not d.is_dir():
        return None
    newest = None
    for p in d.glob("still_*.jpg"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if newest is None or m > newest:
            newest = m
    if newest is None:
        return None
    return max(0.0, _now().timestamp() - float(newest))


def _lock_age_s(lock: dict[str, Any] | None, session_id: str = "") -> float | None:
    """Age of the capture lock / session start, for booking grace windows."""
    if lock:
        for key in ("acquired_utc", "started_utc"):
            raw = lock.get(key)
            when = _parse_when(str(raw or ""))
            if when is not None:
                return max(0.0, (_now() - when).total_seconds())
    sid = str(session_id or (lock or {}).get("session_id") or "")
    # streamers_20261122T000311Z_CFB_SAT_C_Nougat32
    parts = sid.split("_")
    for part in parts:
        if len(part) >= 16 and part[8:9] == "T" and part.endswith("Z"):
            when = _parse_when(part)
            if when is not None:
                return max(0.0, (_now() - when).total_seconds())
    return None


def _holder_alive(lock: dict[str, Any] | None) -> bool | None:
    """True/False if we can tell; None if unknown."""
    if not lock:
        return None
    pid = lock.get("holder_pid")
    if not pid:
        return None
    try:
        import os

        os.kill(int(pid), 0)
        return True
    except (OSError, SystemError, ValueError, TypeError):
        # Windows often rejects signal 0 — fall back to OpenProcess.
        try:
            import ctypes

            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            alive = bool(h)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
            return alive
        except Exception:
            return None


def _booking_tape_strikes_path(root: Path) -> Path:
    return ensure_data_layout(root) / "indexes" / "booking_tape_strikes.json"


def _bump_tape_strike(key: str, *, root: Path, bad: bool) -> int:
    path = _booking_tape_strikes_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        data = {}
    row = data.get(key) or {"n": 0}
    if bad:
        row["n"] = int(row.get("n") or 0) + 1
    else:
        row["n"] = 0
    row["utc"] = _now_iso()
    data[key] = row
    try:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    return int(row["n"])


def check_booking_tape(
    *,
    root: Path | None = None,
    max_age_s: float = BOOKING_STILL_MAX_AGE_S,
    page_age_s: float = BOOKING_STILL_PAGE_AGE_S,
    grace_s: float = BOOKING_TAPE_GRACE_S,
) -> dict[str, Any]:
    """Active recording-schedule booking must have advancing tape on each stream.

    Soft stall (holder alive, stills a bit late under dual-capture load) is
    logged only. Email only after a long stall + consecutive strikes, or a
    dead holder.
    """
    root = ensure_data_layout(root)
    out: dict[str, Any] = {
        "ok": True,
        "checked_utc": _now_iso(),
        "issues": [],
        "notifies": [],
        "warming": [],
        "soft_stalls": [],
    }
    try:
        from .recording_schedule import publish_recording_schedule
        from .locks import get_lock

        board = publish_recording_schedule(root, rebuild_plan=False)
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = str(exc)
        return out
    if not board.get("override_active") and not board.get("active_booking"):
        # No locked booking — nothing to enforce.
        out["skipped"] = "no_active_booking"
        return out
    assignments = list(board.get("assignments") or [])
    if not assignments:
        out["skipped"] = "no_assignments"
        return out
    for a in assignments:
        iid = str(a.get("instance_id") or "")
        cid = str(a.get("channel_id") or "")
        if not iid or not cid:
            continue
        lock = get_lock("streamers", iid, root=root)
        sid = str((lock or {}).get("session_id") or "") if lock else ""
        age = _session_still_age_s(sid, root) if sid and not sid.startswith("starting_") else None
        lock_age = _lock_age_s(lock, sid)
        strike_key = f"{iid}:{cid}"
        # Fresh lock with no/stale stills yet — warming up, not a dead take.
        warming = bool(
            lock
            and sid
            and not sid.startswith("starting_")
            and lock_age is not None
            and lock_age < float(grace_s)
            and (age is None or age > float(max_age_s))
        )
        if warming:
            _bump_tape_strike(strike_key, root=root, bad=False)
            out["warming"].append(
                {
                    "instance_id": iid,
                    "channel_id": cid,
                    "session_id": sid,
                    "lock_age_s": lock_age,
                    "still_age_s": age,
                    "why": "tape_grace",
                }
            )
            continue
        alive = _holder_alive(lock)
        soft_stall = bool(
            lock
            and sid
            and not sid.startswith("starting_")
            and alive is True
            and age is not None
            and float(max_age_s) < float(age) <= float(page_age_s)
        )
        if soft_stall:
            strikes = _bump_tape_strike(strike_key, root=root, bad=True)
            out["soft_stalls"].append(
                {
                    "instance_id": iid,
                    "channel_id": cid,
                    "session_id": sid,
                    "still_age_s": age,
                    "strikes": strikes,
                    "why": f"soft_stall:{age:.0f}s",
                }
            )
            # Do not email soft stalls — dual CFB stills routinely lag 90–180s.
            _emit(
                "booking_tape_soft_stall",
                detail=f"{cid} on {iid}: stills_age={age:.0f}s holder_alive strikes={strikes}",
                instance_id=iid,
                session_id=sid,
                ok=True,
                extra={"still_age_s": age, "strikes": strikes},
                root=root,
            )
            continue
        bad = (
            not lock
            or sid.startswith("starting_")
            or age is None
            or age > float(page_age_s)
            or alive is False
        )
        if not bad:
            _bump_tape_strike(strike_key, root=root, bad=False)
            continue
        # Alive holder + no stills yet past grace → still soft until page_age.
        if (
            lock
            and sid
            and not sid.startswith("starting_")
            and alive is True
            and age is None
            and (lock_age or 0) < float(page_age_s)
        ):
            _bump_tape_strike(strike_key, root=root, bad=True)
            out["soft_stalls"].append(
                {
                    "instance_id": iid,
                    "channel_id": cid,
                    "why": "no_stills_holder_alive",
                    "lock_age_s": lock_age,
                }
            )
            continue
        strikes = _bump_tape_strike(strike_key, root=root, bad=True)
        why = (
            "no_lock"
            if not lock
            else (
                "holder_dead"
                if alive is False
                else (
                    "starting_only"
                    if sid.startswith("starting_")
                    else ("no_stills" if age is None else f"stills_stale:{age:.0f}s")
                )
            )
        )
        issue = {
            "instance_id": iid,
            "channel_id": cid,
            "booking_id": a.get("booking_id") or (board.get("active_booking") or {}).get("id"),
            "session_id": sid or None,
            "still_age_s": age,
            "lock_age_s": lock_age,
            "holder_alive": alive,
            "strikes": strikes,
            "why": why,
        }
        out["issues"].append(issue)
        # Only a proven-dead holder pages hard. no_lock / starting_ / lagging
        # stills are desk start lag under dual CFB — strike + log, never email.
        hard_now = why == "holder_dead" or alive is False
        if why == "no_lock":
            _emit(
                "booking_tape_no_lock",
                detail=f"{cid} on {iid}: no_lock strike={strikes} (soft — start lag)",
                instance_id=iid,
                session_id=sid or None,
                ok=True,
                extra=issue,
                root=root,
            )
            continue
        if not hard_now and strikes < int(BOOKING_TAPE_STRIKES_TO_PAGE):
            _emit(
                "booking_tape_strike",
                detail=f"{cid} on {iid}: {issue['why']} strike={strikes}/{BOOKING_TAPE_STRIKES_TO_PAGE}",
                instance_id=iid,
                session_id=sid or None,
                ok=False,
                extra=issue,
                root=root,
            )
            continue
        if not hard_now:
            # Soft class — emit for desk, never page (notify gate also blocks).
            _emit(
                "booking_tape_soft_page_suppressed",
                detail=f"{cid} on {iid}: {issue['why']} strikes={strikes}",
                instance_id=iid,
                session_id=sid or None,
                ok=True,
                extra=issue,
                root=root,
            )
            continue
        detail = (
            f"booking {issue['booking_id']} {cid} on {iid}: {issue['why']} "
            f"session={sid or '—'} holder_alive={alive} "
            f"(page after stills >{page_age_s:.0f}s or dead holder)"
        )
        n = _notify("booking_no_tape", detail=detail, dedupe_key=f"{iid}:{cid}", root=root)
        out["notifies"].append(n)
        _emit(
            "booking_no_tape",
            detail=detail,
            instance_id=iid,
            session_id=sid or None,
            ok=False,
            extra={**issue, "notify": n},
            root=root,
        )
    # Pair health: dual booking with only one side taping is still a failure.
    expected = [a for a in assignments if a.get("instance_id") and a.get("channel_id")]
    healthy_n = len(expected) - len(out["issues"])
    out["pair"] = {
        "expected": len(expected),
        "healthy": max(0, healthy_n),
        "broken": bool(len(expected) >= 2 and 0 < healthy_n < len(expected)),
    }
    if out["pair"]["broken"]:
        ab = (board.get("active_booking") or {}).get("id") or "booking"
        detail = (
            f"booking pair broken id={ab}: {out['pair']['healthy']}/{out['pair']['expected']} "
            f"streams have tape. Issues={[i.get('channel_id') for i in out['issues']]}"
        )
        n = _notify("booking_pair_broken", detail=detail, dedupe_key=str(ab), root=root)
        out["notifies"].append(n)
        out["pair"]["notify"] = n
        _emit(
            "booking_pair_broken",
            detail=detail,
            ok=False,
            extra=out["pair"],
            root=root,
        )
    out["ok"] = not out["issues"] and not out["pair"]["broken"]
    path = root / "indexes" / "BOOKING_TAPE_GUARD.json"
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def _channel_tokens(cid: str, *, root: Path | None = None) -> set[str]:
    raw = str(cid or "")
    toks = {t for t in raw.replace("-", "_").upper().split("_") if len(t) >= 3}
    # Pull shortcut title words for sports/events.
    try:
        from .streamers_open import get_shortcut

        sc = get_shortcut(raw, root)
        blob = " ".join(
            str(sc.get(k) or "")
            for k in ("search_query", "channel_title", "channel_title_match", "group")
        )
        for w in blob.replace("|", " ").replace(":", " ").split():
            w = "".join(ch for ch in w.upper() if ch.isalnum())
            if len(w) >= 4:
                toks.add(w)
    except Exception:
        pass
    # Common aliases.
    if "FOX" in toks and "NEWS" in toks:
        toks.update({"FOXNEWS", "FOX"})
    if "TNF" in toks or "PRIME" in toks:
        toks.update({"NFL", "FOOTBALL", "PRIME", "AMAZON"})
    if "CNN" in toks:
        toks.add("CNN")
    if "ESPN" in toks:
        toks.update({"ESPN", "ESPN2", "ESPNU"})
    if "ESPN2" in toks or cid.upper().startswith("ESPN2"):
        toks.update({"ESPN", "ESPN2"})
    if "CFB" in toks or "SAT" in toks:
        toks.update({"CFB", "COLLEGE", "FOOTBALL", "ESPN", "ESPN2", "ESPNU"})
    if any(t in toks for t in ("TNF", "MNF", "NFL")):
        toks.update({"NFL", "FOOTBALL"})
    return toks


def _identity_blob(row: dict[str, Any]) -> str:
    parts = [
        row.get("selected_title"),
        row.get("program_title"),
        row.get("program_key"),
        row.get("network"),
        row.get("calls"),
        row.get("channel_id"),
        str(row.get("channel_number") or ""),
    ]
    return " ".join(str(p) for p in parts if p).upper()


def _sports_booking_ok(cid: str, blob: str) -> bool:
    """Sports chrome rarely prints the network name — game card is enough."""
    cu = str(cid or "").upper()
    if not any(cu.startswith(p) or p in cu.split("_") for p in _SPORTS_BOOKING_PREFIXES):
        return False
    return any(m in blob for m in _SPORTS_BLOB_MARKERS)


def check_booking_identity(
    *,
    root: Path | None = None,
    grace_s: float = BOOKING_IDENTITY_GRACE_S,
) -> dict[str, Any]:
    """Booked channel_id must roughly match on-screen identity (STREAM_STATUS)."""
    root = ensure_data_layout(root)
    out: dict[str, Any] = {
        "ok": True,
        "checked_utc": _now_iso(),
        "issues": [],
        "notifies": [],
        "skipped_rows": [],
    }
    try:
        from .recording_schedule import publish_recording_schedule
        from .stream_status import fleet_rows
        from .locks import get_lock

        board = publish_recording_schedule(root, rebuild_plan=False)
        fleet = {str(r.get("instance_id")): r for r in (fleet_rows(root) or [])}
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = str(exc)
        return out
    if not board.get("override_active") and not board.get("active_booking"):
        out["skipped"] = "no_active_booking"
        return out
    for a in board.get("assignments") or []:
        iid = str(a.get("instance_id") or "")
        cid = str(a.get("channel_id") or "")
        if not iid or not cid:
            continue
        # ON_AIR filler bookings: any live identity is fine.
        if cid.upper() in {"ON_AIR_CONTINUE", "ON_AIR"}:
            continue
        lock = None
        try:
            lock = get_lock("streamers", iid, root=root)
        except Exception:
            lock = None
        sid = str((lock or {}).get("session_id") or "")
        lock_age = _lock_age_s(lock, sid)
        if (
            lock
            and sid
            and not sid.startswith("starting_")
            and lock_age is not None
            and lock_age < float(grace_s)
        ):
            out["skipped_rows"].append(
                {"instance_id": iid, "channel_id": cid, "why": "identity_grace"}
            )
            continue
        row = fleet.get(iid) or {}
        # No identity yet — skip (tape guard covers blank); don't false-page.
        blob = _identity_blob(row)
        if len(blob) < 4:
            continue
        want = _channel_tokens(cid, root=root)
        if not want:
            continue
        hit = any(tok in blob for tok in want)
        # Session labels are not glass — do not trust sid alone.
        if not hit and _sports_booking_ok(cid, blob):
            hit = True
        if hit:
            continue
        issue = {
            "instance_id": iid,
            "channel_id": cid,
            "on_screen": blob[:160],
            "want_tokens": sorted(want)[:12],
            "why": "identity_mismatch",
        }
        out["issues"].append(issue)
        detail = (
            f"booking wrong channel {cid} on {iid}: on_screen={blob[:120]!r} "
            f"want_any_of={sorted(want)[:8]}"
        )
        n = _notify("booking_wrong_channel", detail=detail, dedupe_key=f"{iid}:{cid}", root=root)
        out["notifies"].append(n)
        _emit(
            "booking_wrong_channel",
            detail=detail,
            instance_id=iid,
            ok=False,
            extra={**issue, "notify": n},
            root=root,
        )
    out["ok"] = not out["issues"]
    path = root / "indexes" / "BOOKING_IDENTITY_GUARD.json"
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def ensure_dump_ready_for_open(
    instance_id: str,
    *,
    root: Path | None = None,
    max_heals: int = 2,
    open_id: str | None = None,
) -> dict[str, Any]:
    """Heal dump circuit before burning a guide-open attempt.

    On refuse: always emit ``adb_hang_classified`` and correlate via ``open_id``.
    """
    from .instances import get_instance
    from .ui_dump import circuit_is_open, heal_adb_for_dump, get_circuit, record_dump_success

    root = ensure_data_layout(root)
    try:
        from .adb_hang_classify import new_open_id

        open_id = open_id or new_open_id()
    except Exception:
        open_id = open_id or f"open_{instance_id}"
    # Never heal/nav over a live take (empty FS dump → BACK → guide).
    try:
        from .adb_gate import refuse_mutate
        from .fleet_clash import refuse_if_live_capture

        why = refuse_mutate(instance_id, root=root, op="nav_ready")
        blocked = refuse_if_live_capture(
            instance_id, root=root, caller="ensure_dump_ready_for_open"
        )
        if why or blocked:
            return {
                "ok": False,
                "ready": False,
                "skipped": True,
                "reason": why or "live_capture_lock",
                "steps": [{"step": "skip_live_capture", "reason": why or "live_capture_lock"}],
                "healed": False,
                "open_id": open_id,
                "clash": blocked,
            }
    except Exception:
        pass
    inst = get_instance(instance_id, root)
    steps: list[dict[str, Any]] = []
    circ = get_circuit(inst, root)
    steps.append({"circuit_before": circ, "open_id": open_id})
    if not circuit_is_open(inst, root):
        return {
            "ok": True,
            "ready": True,
            "steps": steps,
            "healed": False,
            "open_id": open_id,
        }
    for i in range(max(1, int(max_heals))):
        try:
            heal = heal_adb_for_dump(inst, root=root, allow_recover_streamers=True)
        except Exception as exc:  # noqa: BLE001
            heal = {"ok": False, "error": str(exc)}
        steps.append({"heal": i + 1, "result": heal})
        try:
            from .fleet_pipeline import _ensure_nav_ready

            ready = _ensure_nav_ready(instance_id, root=root)
            steps.append({"nav_ready": ready})
        except Exception as exc:  # noqa: BLE001
            steps.append({"nav_ready_error": str(exc)})
        if not circuit_is_open(inst, root):
            try:
                record_dump_success(inst, root=root)
            except Exception:
                pass
            _emit(
                "dump_ready_after_heal",
                detail=instance_id,
                instance_id=instance_id,
                ok=True,
                extra={"steps": steps, "open_id": open_id},
                root=root,
            )
            return {
                "ok": True,
                "ready": True,
                "healed": True,
                "steps": steps,
                "open_id": open_id,
            }
    # Still open — classify hang, page class, refuse blind open.
    circ_after = get_circuit(inst, root)
    hang_receipt = None
    try:
        from .adb_hang_classify import build_hang_receipt, page_hang_class

        hang_receipt = build_hang_receipt(
            inst,
            root=root,
            dump_reason=str(circ_after.get("last_reason") or "dump_circuit_open"),
            dump_error=str(circ_after.get("last_error") or ""),
            open_id=open_id,
            caller="ensure_dump_ready_for_open",
            circuit=circ_after,
        )
        hang_n = page_hang_class(
            hang_receipt,
            root=root,
            context=f"blocked_open after {max_heals} heals",
        )
    except Exception as exc:  # noqa: BLE001
        hang_n = {"ok": False, "error": str(exc)}
        try:
            from .adb_hang_classify import ensure_attributed_or_page_unattributed

            ensure_attributed_or_page_unattributed(
                receipt=hang_receipt,
                instance_id=instance_id,
                open_id=open_id,
                root=root,
                context="ensure_dump_ready_for_open",
            )
        except Exception:
            pass
    n = _notify(
        "dump_circuit_live_sports",
        detail=(
            f"dump circuit still open on {instance_id} after {max_heals} heals — "
            f"blocking guide-open attempt"
            + (
                f" hang={hang_receipt.get('class')}"
                if hang_receipt and hang_receipt.get("class")
                else ""
            )
        ),
        dedupe_key=str(instance_id),
        root=root,
    )
    _emit(
        "dump_not_ready_blocked_open",
        detail=instance_id,
        instance_id=instance_id,
        ok=False,
        extra={
            "steps": steps,
            "notify": n,
            "open_id": open_id,
            "hang_class": (hang_receipt or {}).get("class"),
            "hang_why": (hang_receipt or {}).get("why"),
            "hang_notify": hang_n,
            "circuit_after": circ_after,
        },
        root=root,
    )
    return {
        "ok": False,
        "ready": False,
        "healed": True,
        "error": "dump_circuit_open",
        "steps": steps,
        "notify": n,
        "open_id": open_id,
        "hang_receipt": hang_receipt,
    }


def write_live_capture_guard_board(*, root: Path | None = None) -> dict[str, Any]:
    """One-glance board: booking tape, identity, TNF hold, shortcut, prove-open."""
    root = ensure_data_layout(root)
    # Board is read-mostly: tape/identity still page (that's the guard).
    # TNF hold status is observational here — farm_loop owns lift+page.
    tape = check_booking_tape(root=root)
    ident = check_booking_identity(root=root)
    try:
        hold = tnf_schedule_owns_instance(root=root)
        hold = {
            **hold,
            "lifted": bool(hold.get("calendar_hold") and not hold.get("owns")),
            "do_record_allowed": not bool(hold.get("owns")),
        }
    except Exception as exc:  # noqa: BLE001
        hold = {"error": str(exc)}
    try:
        # Freshness pages only when next TNF <48h — safe on the board tick.
        fresh = check_tnf_shortcut_freshness(root=root)
    except Exception as exc:  # noqa: BLE001
        fresh = {"error": str(exc)}
    prove_path = root / "indexes" / "PROVE_OPEN.json"
    prove = {}
    if prove_path.is_file():
        try:
            prove = json.loads(prove_path.read_text(encoding="utf-8"))
        except Exception:
            prove = {}
    board = {
        "checked_utc": _now_iso(),
        "booking_tape": {
            "ok": tape.get("ok"),
            "skipped": tape.get("skipped"),
            "issues": len(tape.get("issues") or []),
            "pair": tape.get("pair"),
        },
        "booking_identity": {
            "ok": ident.get("ok"),
            "skipped": ident.get("skipped"),
            "issues": len(ident.get("issues") or []),
        },
        "tnf_hold": hold,
        "shortcut_freshness": {
            "ok": fresh.get("ok"),
            "fresh": fresh.get("fresh"),
            "search_query": fresh.get("search_query"),
            "age_days": fresh.get("age_days"),
            "next_tnf_utc": fresh.get("next_tnf_utc"),
        },
        "prove_open": {
            "ok": prove.get("ok"),
            "results": len(prove.get("results") or []),
            "checked_utc": prove.get("checked_utc"),
        },
    }
    ok = (
        bool(tape.get("ok", True) or tape.get("skipped"))
        and bool(ident.get("ok", True) or ident.get("skipped"))
        and bool(fresh.get("ok", True))
    )
    board["ok"] = ok
    json_path = root / "indexes" / "LIVE_CAPTURE_GUARD.json"
    md_path = root / "indexes" / "LIVE_CAPTURE_GUARD.md"
    json_path.write_text(json.dumps(board, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Live capture guard",
        "",
        f"Checked `{board['checked_utc']}` · ok **{ok}**",
        "",
        f"- Booking tape: **{board['booking_tape'].get('ok')}** "
        f"(issues={board['booking_tape'].get('issues')} "
        f"pair={board['booking_tape'].get('pair')})",
        f"- Booking identity: **{board['booking_identity'].get('ok')}** "
        f"(issues={board['booking_identity'].get('issues')})",
        f"- TNF hold: calendar={hold.get('calendar_hold')} owns={hold.get('owns')} "
        f"lifted={hold.get('lifted')} — {hold.get('why')}",
        f"- Shortcut: query={fresh.get('search_query')!r} age_days={fresh.get('age_days')} "
        f"next={fresh.get('next_tnf_utc')} fresh={fresh.get('fresh')}",
        f"- Prove-open: ok={prove.get('ok')} results={len(prove.get('results') or [])}",
        "",
        "Fix: booth refresh TNF_PRIME · capture_pause off · schedule run-due · "
        "ON_AIR if named open dead",
        "",
    ]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    board["paths"] = {"json": str(json_path), "md": str(md_path)}
    return board


def page_dump_circuit_live_sports(
    *,
    instance_id: str,
    root: Path | None = None,
    hang_receipt: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Escalate dump circuit-open when live sports pressure or TNF booking is on.

    Prefer paging ``adb_hang_classified:<class>`` when a hang receipt exists.
    Skip email while a take is live — empty fullscreen dumps are normal and
    were false-positive paging during CFB dual capture.
    """
    try:
        from .adb_gate import instance_capture_live

        if instance_capture_live(instance_id, root=root):
            _emit(
                "dump_circuit_live_sports",
                detail=f"skip_notify capture_live on {instance_id}",
                instance_id=instance_id,
                ok=True,
                extra={
                    "skipped": True,
                    "reason": "capture_live",
                    "hang_class": (hang_receipt or {}).get("class"),
                },
                root=root,
            )
            return {"ok": True, "skipped": True, "reason": "capture_live"}
    except Exception:
        pass
    try:
        from .farm_loop import live_sports_pressure

        live = live_sports_pressure(root=root)
    except Exception:
        live = {"active": False}
    booking_hot = False
    try:
        from .recording_schedule import publish_recording_schedule

        board = publish_recording_schedule(root, rebuild_plan=False)
        ab = board.get("active_booking") or {}
        blob = json.dumps(ab).upper()
        booking_hot = any(k in blob for k in ("TNF", "NFL", "MNF", "CFB", "NBA", "NHL"))
    except Exception:
        pass
    # Soft fullscreen empty dumps — never email during sports; log only.
    hang_class = str((hang_receipt or {}).get("class") or "")
    soft_empty = hang_class in {
        "",
        "adb_contended",
        "empty_hierarchy",
        "soft_empty",
        "dump_flake",
    }
    hang_n = None
    if hang_receipt and hang_receipt.get("attributed") and not soft_empty:
        try:
            from .adb_hang_classify import page_hang_class

            hang_n = page_hang_class(
                hang_receipt,
                root=root,
                context=f"circuit_open live={live.get('why') or booking_hot}",
            )
        except Exception as exc:  # noqa: BLE001
            hang_n = {"ok": False, "error": str(exc)}
    if not live.get("active") and not booking_hot:
        return hang_n
    if soft_empty:
        _emit(
            "dump_circuit_live_sports",
            detail=f"skip_notify soft_empty on {instance_id} hang={hang_class or 'none'}",
            instance_id=instance_id,
            ok=True,
            extra={"skipped": True, "reason": "soft_empty", "hang_class": hang_class or None},
            root=root,
        )
        return {"ok": True, "skipped": True, "reason": "soft_empty", "hang_notify": hang_n}
    detail = (
        f"ui_dump_circuit_open on {instance_id} during live sports "
        f"({live.get('why') or 'booking'})"
        + (f" hang={hang_class}" if hang_class else "")
        + " — guide open / capture at risk"
    )
    n = _notify(
        "dump_circuit_live_sports",
        detail=detail,
        dedupe_key=str(instance_id),
        root=root,
    )
    _emit(
        "dump_circuit_live_sports",
        detail=detail,
        instance_id=instance_id,
        ok=False,
        extra={
            "notify": n,
            "live": live,
            "hang_class": hang_class,
            "open_id": (hang_receipt or {}).get("open_id"),
            "hang_notify": hang_n,
        },
        root=root,
    )
    return n


# Linear history chips that poison CFB/NFL search-open (TNF-class).
POISON_GUIDE_TITLES = frozenset(
    {
        "ESPNU",
        "ESPN",
        "ESPN2",
        "ESPN+",
        "ESPN 2",
        "CMA",
        "CMA AWARDS",
    }
)


def sync_upcoming_sports_guides(
    *,
    root: Path | None = None,
    horizon_hours: float = 96.0,
) -> dict[str, Any]:
    """Force job.guide ← shortcut for sports jobs in the next horizon (CFB weekend).

    Also clears poison linear chips (ESPNU) even when search_query already matches.
    """
    from .scheduler import load_jobs, save_jobs
    from .farm_loop import job_looks_live_sports

    root = ensure_data_layout(root)
    data = load_jobs(root)
    now = _now()
    synced: list[dict[str, Any]] = []
    cleared_poison: list[dict[str, Any]] = []
    for job in data.get("jobs") or []:
        if str(job.get("status") or "") not in {"scheduled", "due"}:
            continue
        sid = str(job.get("shortcut_id") or job.get("channel_id") or "")
        if not job_looks_live_sports(job) and not sid.upper().startswith(
            ("CFB_", "NFL_", "TNF", "SNF")
        ):
            continue
        start = _parse_when(str(job.get("start_utc") or ""))
        if start is None:
            continue
        if start > now + timedelta(hours=float(horizon_hours)):
            continue
        if start < now - timedelta(hours=2):
            continue
        guide = dict(job.get("guide") or {})
        prev_t = str(guide.get("channel_title") or "").strip()
        row = sync_job_guide_from_shortcut(job, root=root)
        guide2 = dict(job.get("guide") or {})
        title2 = str(guide2.get("channel_title") or "").strip()
        # If shortcut still left a poison chip (or sync skipped), clear match so
        # search ranks live cards instead of ESPNU history.
        if title2.upper() in POISON_GUIDE_TITLES and sid.upper().startswith(("CFB_", "NFL_")):
            guide2["channel_title"] = ""
            guide2["channel_title_match"] = ""
            guide2["poison_title_cleared"] = prev_t or title2
            guide2["poison_cleared_utc"] = _now_iso()
            job["guide"] = guide2
            cleared_poison.append(
                {
                    "job_id": job.get("job_id"),
                    "label": job.get("label"),
                    "was": prev_t or title2,
                    "shortcut_id": sid,
                }
            )
            row = {**row, "poison_cleared": True}
        if row.get("synced") or row.get("poison_cleared"):
            synced.append({"job_id": job.get("job_id"), "label": job.get("label"), **row})
    if synced or cleared_poison:
        save_jobs(data, root)
        _emit(
            "sports_guides_synced_weekend",
            detail=f"synced={len(synced)} poison={len(cleared_poison)}",
            ok=True,
            extra={"synced": synced, "cleared_poison": cleared_poison},
            root=root,
        )
    return {
        "ok": True,
        "synced": synced,
        "cleared_poison": cleared_poison,
        "checked_utc": _now_iso(),
    }


def unbake_future_tnf_guides(*, root: Path | None = None) -> dict[str, Any]:
    """Far TNF jobs must not carry this week's team forever (Colts bake-forward)."""
    from .scheduler import load_jobs, save_jobs
    from .tnf_thursday import CHANNEL_ID

    root = ensure_data_layout(root)
    data = load_jobs(root)
    now = _now()
    cleared: list[dict[str, Any]] = []
    for job in data.get("jobs") or []:
        if str(job.get("channel_id") or "").upper() != CHANNEL_ID:
            continue
        if str(job.get("status") or "") != "scheduled":
            continue
        start = _parse_when(str(job.get("start_utc") or ""))
        if start is None or start < now + timedelta(days=2):
            continue
        guide = dict(job.get("guide") or {})
        prev_q = str(guide.get("search_query") or "")
        # Generic seed — booth refreshes shortcut + preflight syncs within 6h.
        if prev_q.lower() in {"", "nfl"} and "Football" in str(guide.get("channel_title") or ""):
            continue
        guide.update(
            {
                "search_query": "NFL",
                "channel_title": "NFL Football",
                "channel_title_match": "NFL Football",
                "source": "tnf_unbaked",
                "previous_search_query": prev_q or None,
                "unbaked_utc": _now_iso(),
                "note": "Team cleared until booth refreshes TNF_PRIME for that week",
            }
        )
        job["guide"] = guide
        cleared.append({"job_id": job.get("job_id"), "label": job.get("label"), "was": prev_q})
    if cleared:
        save_jobs(data, root)
        _emit(
            "tnf_guides_unbaked",
            detail=f"cleared={len(cleared)}",
            ok=True,
            extra={"cleared": cleared},
            root=root,
        )
    return {"ok": True, "cleared": cleared}


def check_tnf_shortcut_freshness(*, root: Path | None = None) -> dict[str, Any]:
    """Page if TNF_PRIME is older than SHORTCUT_FRESH_DAYS and next TNF is <48h away."""
    from .scheduler import list_jobs
    from .streamers_open import get_shortcut
    from .tnf_thursday import CHANNEL_ID

    out: dict[str, Any] = {"ok": True, "fresh": True, "checked_utc": _now_iso()}
    try:
        sc = get_shortcut(CHANNEL_ID, root)
    except Exception as exc:  # noqa: BLE001
        n = _notify(
            "sports_shortcut_stale",
            detail=f"TNF_PRIME shortcut missing: {exc}",
            dedupe_key="TNF_PRIME",
            root=root,
        )
        return {"ok": False, "fresh": False, "error": str(exc), "notify": n}
    confirmed = _parse_when(str(sc.get("confirmed_utc") or ""))
    age_days = None
    if confirmed is not None:
        age_days = (_now() - confirmed).total_seconds() / 86400.0
    out["search_query"] = sc.get("search_query")
    out["confirmed_utc"] = sc.get("confirmed_utc")
    out["age_days"] = age_days
    next_tnf = None
    for job in list_jobs(root):
        if str(job.get("channel_id") or "").upper() != CHANNEL_ID:
            continue
        if str(job.get("status") or "") not in {"scheduled", "due"}:
            continue
        start = _parse_when(str(job.get("start_utc") or ""))
        if start is None or start < _now() - timedelta(hours=1):
            continue
        if next_tnf is None or start < next_tnf:
            next_tnf = start
    out["next_tnf_utc"] = next_tnf.isoformat() if next_tnf else None
    soon = next_tnf is not None and next_tnf <= _now() + timedelta(hours=48)
    stale = age_days is None or age_days >= SHORTCUT_FRESH_DAYS
    # Also stale if query is a generic seed while a game is soon.
    generic = str(sc.get("search_query") or "").strip().upper() in {"", "NFL", "NFL FOOTBALL"}
    if soon and (stale or generic):
        out["ok"] = False
        out["fresh"] = False
        detail = (
            f"TNF_PRIME stale/generic before kickoff: query={sc.get('search_query')!r} "
            f"age_days={age_days!r} confirmed={sc.get('confirmed_utc')} "
            f"next_tnf={out['next_tnf_utc']}. "
            f"Re-run: open search --query <team> --title-contains 'NFL Football' --save-as TNF_PRIME"
        )
        n = _notify("sports_shortcut_stale", detail=detail, dedupe_key="TNF_PRIME", root=root)
        out["notify"] = n
        _emit(
            "sports_shortcut_stale",
            detail=detail,
            ok=False,
            extra=out,
            root=root,
        )
    return out


def prove_open_upcoming_sports(
    *,
    root: Path | None = None,
    execute: bool = True,
    skip_if_capture_busy: bool = True,
) -> dict[str, Any]:
    """T-30m prove-open: search+open must yield a playable card before the job fires."""
    from .scheduler import load_jobs, save_jobs
    from .farm_loop import job_looks_live_sports
    from .streamers_open import open_shortcut, search_open

    root = ensure_data_layout(root)
    data = load_jobs(root)
    now = _now()
    results: list[dict[str, Any]] = []
    skipped_busy = 0
    changed = False
    for job in data.get("jobs") or []:
        if str(job.get("status") or "") not in {"scheduled", "due"}:
            continue
        if not job_looks_live_sports(job) and "TNF" not in str(job.get("channel_id") or "").upper():
            continue
        start = _parse_when(str(job.get("start_utc") or ""))
        if start is None:
            continue
        lead = start - timedelta(minutes=PROVE_OPEN_LEAD_MIN)
        trail = start + timedelta(minutes=PROVE_OPEN_TRAIL_MIN)
        if not (lead <= now <= trail):
            continue
        prior = job.get("prove_open") if isinstance(job.get("prove_open"), dict) else {}
        if prior.get("ok") is True:
            results.append({"job_id": job.get("job_id"), "skipped": "already_proved"})
            continue
        if prior.get("checked_utc") and prior.get("ok") is False:
            # Re-try every prove window tick until ok or job starts.
            tried = _parse_when(str(prior.get("checked_utc") or ""))
            if tried and now - tried < timedelta(minutes=8):
                results.append({"job_id": job.get("job_id"), "skipped": "prove_cooldown"})
                continue
        sync_job_guide_from_shortcut(job, root=root)
        iid = str(job.get("instance_id") or "Nougat32")
        if skip_if_capture_busy:
            try:
                from .locks import get_lock
                from .adb_gate import refuse_mutate

                lock = get_lock("streamers", iid, root=root)
                sess = str((lock or {}).get("session_id") or "")
                if lock and sess and not sess.startswith("starting_"):
                    results.append(
                        {
                            "job_id": job.get("job_id"),
                            "skipped": "capture_busy",
                            "instance_id": iid,
                        }
                    )
                    skipped_busy += 1
                    continue
                gate = refuse_mutate(iid, root=root, op="prove_open")
                if gate:
                    results.append(
                        {
                            "job_id": job.get("job_id"),
                            "skipped": gate,
                            "instance_id": iid,
                        }
                    )
                    skipped_busy += 1
                    continue
            except Exception:
                pass
        sid = str(job.get("shortcut_id") or job.get("channel_id") or "")
        entry: dict[str, Any] = {
            "job_id": job.get("job_id"),
            "label": job.get("label"),
            "instance_id": iid,
            "checked_utc": _now_iso(),
        }
        if not execute:
            entry["skipped"] = "dry_run"
            results.append(entry)
            continue
        try:
            if sid:
                opened = open_shortcut(sid, instance_id=iid, root=root)
            else:
                g = job.get("guide") or {}
                opened = search_open(
                    query=str(g.get("search_query") or ""),
                    instance_id=iid,
                    title_contains=str(g.get("channel_title_match") or g.get("channel_title") or "")
                    or None,
                    open_player=True,
                    save_as=None,
                    kind="sports",
                    root=root,
                )
        except Exception as exc:  # noqa: BLE001
            opened = {"ok": False, "error": str(exc)}
        ok = bool(opened.get("ok")) and not opened.get("error")
        entry.update(
            {
                "ok": ok,
                "error": opened.get("error"),
                "selected_title": opened.get("selected_title"),
                "query": opened.get("query"),
                "place": opened.get("place") or opened.get("final_place"),
            }
        )
        job["prove_open"] = entry
        changed = True
        if not ok:
            detail = (
                f"PROVE-OPEN FAIL {job.get('label') or sid} job={job.get('job_id')} "
                f"in {PROVE_OPEN_LEAD_MIN:.0f}m window: {opened.get('error')} "
                f"selected={opened.get('selected_title')!r}"
            )
            n = _notify(
                "prove_open_failed",
                detail=detail,
                dedupe_key=str(job.get("job_id") or sid),
                root=root,
            )
            entry["notify"] = n
            _emit(
                "prove_open_failed",
                detail=detail,
                job_id=str(job.get("job_id") or "") or None,
                instance_id=iid,
                ok=False,
                extra=entry,
                root=root,
            )
        else:
            _emit(
                "prove_open_ok",
                detail=str(entry.get("selected_title") or sid),
                job_id=str(job.get("job_id") or "") or None,
                instance_id=iid,
                ok=True,
                extra=entry,
                root=root,
            )
        results.append(entry)
    if changed:
        save_jobs(data, root)
    path = root / "indexes" / "PROVE_OPEN.json"
    board = {
        "ok": all(r.get("ok", True) for r in results if "ok" in r),
        "results": results,
        "skipped": skipped_busy,
        "checked_utc": _now_iso(),
    }
    path.write_text(json.dumps(board, indent=2) + "\n", encoding="utf-8")
    return board


def preflight_sports_jobs(*, root: Path | None = None) -> dict[str, Any]:
    """Sync + page stale sports guides for jobs starting soon; freshness + unbake."""
    from .scheduler import load_jobs, save_jobs
    from .farm_loop import job_looks_live_sports

    root = ensure_data_layout(root)
    unbaked = unbake_future_tnf_guides(root=root)
    weekend = sync_upcoming_sports_guides(root=root, horizon_hours=max(96.0, GUIDE_STALE_HORIZON_H * 4))
    fresh = check_tnf_shortcut_freshness(root=root)
    data = load_jobs(root)
    synced = list(weekend.get("synced") or [])
    stale_pages = []
    seen = {str(r.get("job_id")) for r in synced}
    for job in data.get("jobs") or []:
        if str(job.get("status") or "") not in {"scheduled", "due"}:
            continue
        if not job_looks_live_sports(job) and "TNF" not in str(job.get("channel_id") or "").upper():
            continue
        start = _parse_when(str(job.get("start_utc") or ""))
        if start is None:
            continue
        if start > _now() + timedelta(hours=GUIDE_STALE_HORIZON_H):
            continue
        if start < _now() - timedelta(hours=1):
            continue
        jid = str(job.get("job_id") or "")
        if jid not in seen:
            row = sync_job_guide_from_shortcut(job, root=root)
            if row.get("synced"):
                synced.append({"job_id": job.get("job_id"), **row})
                seen.add(jid)
        page = page_sports_guide_stale(job, root=root)
        if page:
            stale_pages.append({"job_id": job.get("job_id"), "notify": page})
    if synced:
        save_jobs(data, root)
    return {
        "ok": bool(fresh.get("ok", True)),
        "synced": synced,
        "stale_pages": stale_pages,
        "unbaked": unbaked,
        "weekend_sync": weekend,
        "shortcut_freshness": fresh,
        "checked_utc": _now_iso(),
    }
