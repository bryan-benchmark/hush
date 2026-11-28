"""Make ADB / lock / job fights obvious — one board + one JSONL.

When something is wrong you should be able to open ``indexes/ADB_CLASH.md``
and see the contradiction in plain English (lock vs job status vs who dumped).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

CLASH_JSON = "ADB_CLASH.json"
CLASH_MD = "ADB_CLASH.md"
CLASH_JSONL = "adb_clash.jsonl"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
    except ValueError:
        return None


def _pid_alive(pid: Any) -> bool | None:
    if not pid:
        return None
    try:
        import psutil

        return bool(psutil.pid_exists(int(pid)))
    except Exception:  # noqa: BLE001
        return None


def board_paths(root: Path | None = None) -> dict[str, Path]:
    root = ensure_data_layout(root)
    idx = root / "indexes"
    return {
        "json": idx / CLASH_JSON,
        "md": idx / CLASH_MD,
        "jsonl": idx / CLASH_JSONL,
    }


def _job_by_id(job_id: str | None, root: Path | None = None) -> dict[str, Any] | None:
    if not job_id:
        return None
    try:
        from .scheduler import load_jobs

        for j in load_jobs(root).get("jobs") or []:
            if str(j.get("job_id") or "") == str(job_id):
                return j
    except Exception:
        return None
    return None


def snapshot_instance(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """Lock + owning job + mutex + last hang for one box."""
    root = ensure_data_layout(root)
    iid = str(instance_id)
    try:
        from .instances import normalize_instance_id

        iid = normalize_instance_id(iid, root)
    except Exception:
        pass
    lock = None
    try:
        from .locks import get_lock

        lock = get_lock("streamers", iid, root=root)
    except Exception as exc:  # noqa: BLE001
        lock = {"error": str(exc)}
    mutex = None
    try:
        from .open_mutex import get_hold

        mutex = get_hold(iid, root=root)
    except Exception:
        mutex = None
    lock_job_id = str((lock or {}).get("job_id") or "") if isinstance(lock, dict) else ""
    lock_sid = str((lock or {}).get("session_id") or "") if isinstance(lock, dict) else ""
    job = _job_by_id(lock_job_id, root) if lock_job_id else None
    # Also surface any *other* job that claims this instance while running.
    other_running: list[dict[str, Any]] = []
    try:
        from .scheduler import load_jobs

        for j in load_jobs(root).get("jobs") or []:
            if str(j.get("instance_id") or "") not in {iid, instance_id}:
                continue
            st = str(j.get("status") or "")
            if st not in {"running", "started"}:
                continue
            if lock_job_id and str(j.get("job_id") or "") == lock_job_id:
                continue
            other_running.append(
                {
                    "job_id": j.get("job_id"),
                    "status": st,
                    "shortcut_id": j.get("shortcut_id") or j.get("channel_id"),
                    "session_id": j.get("session_id"),
                    "started_utc": j.get("started_utc"),
                }
            )
    except Exception:
        pass
    last_hang = None
    try:
        path = root / "indexes" / "adb_hang_receipts.jsonl"
        if path.is_file():
            for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(row.get("instance_id") or "") in {iid, instance_id}:
                    last_hang = {
                        "utc": row.get("utc"),
                        "class": row.get("class"),
                        "caller": row.get("caller"),
                        "why": row.get("why"),
                        "open_id": row.get("open_id"),
                        "dump_reason": row.get("dump_reason"),
                    }
                    break
    except Exception:
        pass
    holder_pid = (lock or {}).get("holder_pid") if isinstance(lock, dict) else None
    return {
        "instance_id": iid,
        "lock": lock,
        "lock_session_id": lock_sid or None,
        "lock_job_id": lock_job_id or None,
        "lock_is_starting": bool(lock_sid.startswith("starting_")),
        "lock_is_live_capture": bool(lock_sid) and not lock_sid.startswith("starting_"),
        "holder_pid": holder_pid,
        "holder_pid_alive": _pid_alive(holder_pid),
        "lock_job": (
            {
                "job_id": job.get("job_id"),
                "status": job.get("status"),
                "shortcut_id": job.get("shortcut_id") or job.get("channel_id"),
                "session_id": job.get("session_id"),
                "started_utc": job.get("started_utc"),
                "last_error": job.get("last_error"),
            }
            if job
            else None
        ),
        "other_running_on_instance": other_running,
        "open_mutex": mutex,
        "last_hang": last_hang,
        "checked_utc": _now_iso(),
    }


def find_clashes(root: Path | None = None) -> list[dict[str, Any]]:
    """Return every lock/job/census contradiction that should be obvious on the board."""
    root = ensure_data_layout(root)
    clashes: list[dict[str, Any]] = []
    instances = ["Nougat32", "Nougat32_1"]
    try:
        from .instances import list_instances

        instances = [
            str(r.get("id"))
            for r in list_instances(root)
            if r.get("id") and r.get("enabled", True)
        ][:6] or instances
    except Exception:
        pass
    for iid in instances:
        snap = snapshot_instance(iid, root=root)
        lock_job = snap.get("lock_job")
        lock_sid = str(snap.get("lock_session_id") or "")
        lock_jid = str(snap.get("lock_job_id") or "")
        hang = snap.get("last_hang") or {}

        if snap.get("lock_is_starting") and lock_job:
            st = str(lock_job.get("status") or "")
            if st not in {"running", "started"}:
                acquired = None
                if isinstance(snap.get("lock"), dict):
                    acquired = _parse_utc(str((snap["lock"] or {}).get("acquired_utc") or ""))
                age_min = None
                if acquired:
                    age_min = round(
                        (datetime.now(timezone.utc) - acquired).total_seconds() / 60.0, 1
                    )
                clashes.append(
                    {
                        "code": "LOCK_STARTING_JOB_NOT_RUNNING",
                        "severity": "P0",
                        "instance_id": iid,
                        "one_line": (
                            f"{iid}: lock holds {lock_sid} for job {lock_jid} but "
                            f"jobs.json status={st!r} (not running) "
                            f"holder_pid={snap.get('holder_pid')} "
                            f"alive={snap.get('holder_pid_alive')} age_min={age_min}"
                        ),
                        "snap": snap,
                    }
                )
        if snap.get("lock_is_live_capture") and hang.get("utc"):
            caller = str(hang.get("caller") or "")
            age = None
            hu = _parse_utc(str(hang.get("utc") or ""))
            if hu:
                age = round((datetime.now(timezone.utc) - hu).total_seconds() / 60.0, 1)
            # Any foreign dump on a live capture in the last 30m is a clash.
            # census / coach / recover / nav ensure_guide are the usual offenders.
            foreign = True
            if age is not None and age <= 30 and foreign:
                clashes.append(
                    {
                        "code": "DUMP_DURING_LIVE_CAPTURE",
                        "severity": "P0",
                        "instance_id": iid,
                        "one_line": (
                            f"{iid}: LIVE capture {lock_sid} (job {lock_jid}) but "
                            f"last hang caller={caller!r} class={hang.get('class')} "
                            f"{age}m ago — do not dump this port while taping "
                            "(census/coach/nav/recover)"
                        ),
                        "snap": snap,
                    }
                )
        for other in snap.get("other_running_on_instance") or []:
            clashes.append(
                {
                    "code": "RUNNING_JOB_WITHOUT_LOCK_OR_WRONG_LOCK",
                    "severity": "P0",
                    "instance_id": iid,
                    "one_line": (
                        f"{iid}: job {other.get('job_id')} status={other.get('status')} "
                        f"channel={other.get('shortcut_id')} session={other.get('session_id')!r} "
                        f"while lock is {lock_sid or 'EMPTY'} job={lock_jid or 'none'}"
                    ),
                    "other": other,
                    "snap": snap,
                }
            )
        # Job running / started with empty session_id
        try:
            from .scheduler import load_jobs

            for j in load_jobs(root).get("jobs") or []:
                if str(j.get("instance_id") or "") != iid:
                    continue
                st = str(j.get("status") or "")
                if st not in {"running", "started"}:
                    continue
                sid = str(j.get("session_id") or "")
                if sid and not sid.startswith("starting_"):
                    continue
                started = _parse_utc(str(j.get("started_utc") or ""))
                age_min = (
                    round((datetime.now(timezone.utc) - started).total_seconds() / 60.0, 1)
                    if started
                    else None
                )
                if age_min is not None and age_min < 1.5:
                    continue
                clashes.append(
                    {
                        "code": "RUNNING_WITHOUT_REAL_SESSION",
                        "severity": "P0",
                        "instance_id": iid,
                        "one_line": (
                            f"{iid}: job {j.get('job_id')} status={st} "
                            f"channel={j.get('shortcut_id') or j.get('channel_id')} "
                            f"session_id={sid or 'NULL'} age_min={age_min} — "
                            "not taping; unlock/fail this attempt"
                        ),
                        "job_id": j.get("job_id"),
                        "age_min": age_min,
                    }
                )
        except Exception:
            pass
    return clashes


def write_clash_board(root: Path | None = None) -> dict[str, Any]:
    """Rewrite ADB_CLASH.md / .json from current contradictions."""
    root = ensure_data_layout(root)
    paths = board_paths(root)
    clashes = find_clashes(root)
    instances = {}
    for c in clashes:
        iid = str(c.get("instance_id") or "")
        if iid and iid not in instances:
            instances[iid] = snapshot_instance(iid, root=root)
    # Always snapshot dual fleet even with zero clashes.
    for iid in ("Nougat32", "Nougat32_1"):
        instances.setdefault(iid, snapshot_instance(iid, root=root))
    payload = {
        "updated_utc": _now_iso(),
        "clash_n": len(clashes),
        "clashes": [
            {k: v for k, v in c.items() if k != "snap"} for c in clashes
        ],
        "instances": instances,
        "how_to_read": (
            "P0 clashes mean jobs.json and active_locks.json disagree, or a dump "
            "ran on a live capture. Fix the named code; do not guess."
        ),
    }
    paths["json"].write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    lines = [
        "# ADB / lock clash board",
        "",
        f"Updated `{payload['updated_utc']}`",
        "",
        f"**Clashes: {len(clashes)}**",
        "",
        "If this is non-zero, do not trust SMS alone — read the one-liners.",
        "",
        "## Clashes",
        "",
    ]
    if not clashes:
        lines.append("_None. Locks and jobs agree; no recent census-on-live hang._")
        lines.append("")
    else:
        lines.append("| Sev | Code | Instance | One-liner |")
        lines.append("|---|---|---|---|")
        for c in clashes:
            lines.append(
                f"| {c.get('severity')} | `{c.get('code')}` | `{c.get('instance_id')}` | "
                f"{c.get('one_line')} |"
            )
        lines.append("")
    lines.extend(["## Instance snapshots", ""])
    for iid, snap in instances.items():
        lj = snap.get("lock_job") or {}
        hang = snap.get("last_hang") or {}
        lines.append(f"### `{iid}`")
        lines.append("")
        lines.append(
            f"- lock session: `{snap.get('lock_session_id')}` job=`{snap.get('lock_job_id')}` "
            f"starting={snap.get('lock_is_starting')} live_capture={snap.get('lock_is_live_capture')}"
        )
        lines.append(
            f"- holder_pid: `{snap.get('holder_pid')}` alive=`{snap.get('holder_pid_alive')}`"
        )
        lines.append(
            f"- lock job status: `{lj.get('status')}` channel=`{lj.get('shortcut_id')}` "
            f"job_session=`{lj.get('session_id')}`"
        )
        lines.append(
            f"- other running on box: `{json.dumps(snap.get('other_running_on_instance') or [])}`"
        )
        lines.append(
            f"- last hang: `{hang.get('utc')}` class=`{hang.get('class')}` "
            f"caller=`{hang.get('caller')}`"
        )
        lines.append(
            f"- open_mutex: `{json.dumps(snap.get('open_mutex'), default=str)[:200]}`"
        )
        lines.append("")
    lines.extend(
        [
            "## Files",
            "",
            f"- JSON: `{paths['json']}`",
            f"- Event log: `{paths['jsonl']}`",
            f"- Locks: `farm/active_locks.json`",
            f"- Jobs: `schedules/jobs.json`",
            f"- Hangs: `indexes/adb_hang_receipts.jsonl`",
            "",
        ]
    )
    paths["md"].write_text("\n".join(lines), encoding="utf-8")
    return payload


def log_clash(
    code: str,
    *,
    detail: str,
    instance_id: str | None = None,
    job_id: str | None = None,
    session_id: str | None = None,
    severity: str = "P0",
    extra: dict[str, Any] | None = None,
    root: Path | None = None,
    refresh_board: bool = True,
) -> dict[str, Any]:
    """Append one clash event to adb_clash.jsonl + farm_run + refresh board."""
    root = ensure_data_layout(root)
    paths = board_paths(root)
    row = {
        "utc": _now_iso(),
        "event": "adb_clash",
        "code": code,
        "severity": severity,
        "detail": detail,
        "instance_id": instance_id,
        "job_id": job_id,
        "session_id": session_id,
        "extra": extra or {},
        "pid": os.getpid(),
    }
    try:
        paths["jsonl"].parent.mkdir(parents=True, exist_ok=True)
        with paths["jsonl"].open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception as exc:  # noqa: BLE001
        row["jsonl_error"] = str(exc)
    try:
        from .farm_ops import emit

        emit(
            "adb_clash",
            detail=f"{code}: {detail}",
            instance_id=instance_id,
            job_id=job_id,
            session_id=session_id,
            ok=False,
            extra={"code": code, "severity": severity, **(extra or {})},
            root=root,
        )
    except Exception as exc:  # noqa: BLE001
        row["emit_error"] = str(exc)
    if refresh_board:
        try:
            row["board"] = write_clash_board(root)
        except Exception as exc:  # noqa: BLE001
            row["board_error"] = str(exc)
    return row


def refuse_if_live_capture(
    instance_id: str,
    *,
    root: Path | None = None,
    caller: str = "unknown",
) -> dict[str, Any] | None:
    """If this box has a real capture lock, refuse ADB work and log the clash."""
    root = ensure_data_layout(root)
    snap = snapshot_instance(instance_id, root=root)
    if not snap.get("lock_is_live_capture"):
        return None
    detail = (
        f"{caller} REFUSED on {snap['instance_id']}: live capture "
        f"{snap.get('lock_session_id')} job={snap.get('lock_job_id')} — "
        "dumping this port causes empty_hierarchy / uiautomator_hang pages"
    )
    log_clash(
        "REFUSE_ADB_ON_LIVE_CAPTURE",
        detail=detail,
        instance_id=str(snap.get("instance_id")),
        job_id=str(snap.get("lock_job_id") or "") or None,
        session_id=str(snap.get("lock_session_id") or "") or None,
        extra={"caller": caller, "snap": {k: snap.get(k) for k in (
            "lock_session_id", "lock_job_id", "lock_job", "last_hang", "holder_pid"
        )}},
        root=root,
    )
    return {
        "ok": False,
        "error": "live_capture_lock",
        "lesson": detail,
        "clash_code": "REFUSE_ADB_ON_LIVE_CAPTURE",
        "lock": snap.get("lock"),
        "lock_job": snap.get("lock_job"),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="ADB/lock clash board + reconcile")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("board", help="Rewrite indexes/ADB_CLASH.md from current state")
    sub.add_parser("show", help="Print clash one-liners")
    sub.add_parser("fix", help="Release mismatched starting_ locks / reset sessionless running")
    args = p.parse_args(argv)
    if args.cmd == "board":
        out = write_clash_board()
        print(json.dumps({"ok": True, "clash_n": out.get("clash_n"), "path": str(board_paths()["md"])}, indent=2))
        return 0
    if args.cmd == "show":
        clashes = find_clashes()
        write_clash_board()
        if not clashes:
            print("NO_CLASHES")
            return 0
        for c in clashes:
            print(f"{c.get('severity')}\t{c.get('code')}\t{c.get('one_line')}")
        return 1 if clashes else 0
    if args.cmd == "fix":
        actions = reconcile_lock_job_mismatches()
        board = write_clash_board()
        print(json.dumps({"ok": True, "actions": actions, "clash_n": board.get("clash_n")}, indent=2, default=str))
        return 0
    return 2


def reconcile_lock_job_mismatches(
    *,
    root: Path | None = None,
    stale_after_min: float = 3.0,
    backoff_min: float = 10.0,
) -> list[dict[str, Any]]:
    """Fix LOCK_STARTING_JOB_NOT_RUNNING + RUNNING_WITHOUT_REAL_SESSION; log each."""
    root = ensure_data_layout(root)
    actions: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    try:
        from .locks import release
        from .scheduler import load_jobs, save_jobs
        from .open_mutex import release_open
    except Exception as exc:  # noqa: BLE001
        return [{"ok": False, "error": f"import:{exc}"}]

    data = load_jobs(root)
    jobs_by_id = {str(j.get("job_id") or ""): j for j in (data.get("jobs") or [])}
    changed = False

    # 1) starting_ lock whose job is not running → release
    for iid in ("Nougat32", "Nougat32_1"):
        snap = snapshot_instance(iid, root=root)
        if not snap.get("lock_is_starting"):
            continue
        jid = str(snap.get("lock_job_id") or "")
        job = jobs_by_id.get(jid)
        st = str((job or {}).get("status") or "")
        if job and st in {"running", "started"}:
            continue
        acquired = None
        if isinstance(snap.get("lock"), dict):
            acquired = _parse_utc(str((snap["lock"] or {}).get("acquired_utc") or ""))
        age_min = (
            (now - acquired).total_seconds() / 60.0 if acquired is not None else 999.0
        )
        if age_min < float(stale_after_min) and job and st in {"running", "started"}:
            continue
        # Always release if job missing or not running past TTL.
        if age_min < float(stale_after_min) and not job:
            pass
        elif age_min < float(stale_after_min) and st not in {"running", "started"}:
            # Job already scheduled — release even sooner (1.5m) so P0 unblocks.
            if age_min < 1.5:
                continue
        detail = (
            f"RELEASE {iid} lock {snap.get('lock_session_id')} — "
            f"job {jid or '?'} status={st or 'MISSING'} age_min={age_min:.1f}"
        )
        try:
            release("streamers", iid, root=root)
        except Exception as exc:  # noqa: BLE001
            actions.append({"ok": False, "error": str(exc), "detail": detail})
            continue
        try:
            release_open(iid, job_id=jid or None, root=root)
        except Exception:
            pass
        log_clash(
            "LOCK_STARTING_JOB_NOT_RUNNING",
            detail=detail,
            instance_id=iid,
            job_id=jid or None,
            session_id=str(snap.get("lock_session_id") or "") or None,
            extra={"age_min": round(age_min, 1), "job_status": st or None, "action": "released"},
            root=root,
        )
        actions.append({"ok": True, "action": "release_lock", "detail": detail})

    # 2) running/started jobs with no real session past TTL → backoff
    for job in data.get("jobs") or []:
        st = str(job.get("status") or "")
        if st not in {"running", "started"}:
            continue
        sid = str(job.get("session_id") or "")
        if sid and not sid.startswith("starting_"):
            continue
        started = _parse_utc(str(job.get("started_utc") or ""))
        age_min = (
            (now - started).total_seconds() / 60.0 if started is not None else 999.0
        )
        if age_min < float(stale_after_min):
            continue
        iid = str(job.get("instance_id") or "Nougat32")
        jid = str(job.get("job_id") or "")
        from datetime import timedelta

        job["status"] = "scheduled"
        job["started_utc"] = None
        job["session_id"] = None
        job["requeue_reason"] = "running_without_session"
        job["next_attempt_utc"] = (now + timedelta(minutes=float(backoff_min))).isoformat()
        job["last_error"] = f"running_without_session after {age_min:.0f}m"
        changed = True
        try:
            release("streamers", iid, root=root)
        except Exception:
            pass
        detail = (
            f"RESET {jid} on {iid}: was {st} with session={sid or 'NULL'} "
            f"age_min={age_min:.1f} → scheduled backoff {backoff_min:.0f}m"
        )
        log_clash(
            "RUNNING_WITHOUT_REAL_SESSION",
            detail=detail,
            instance_id=iid,
            job_id=jid,
            session_id=sid or None,
            extra={"age_min": round(age_min, 1), "action": "requeue_backoff"},
            root=root,
        )
        actions.append({"ok": True, "action": "requeue_backoff", "detail": detail})

    if changed:
        save_jobs(data, root)
    write_clash_board(root)
    return actions
