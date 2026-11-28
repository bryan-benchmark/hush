"""Schedule-driven dual-stream autonomy test.

Books two Streamers jobs for a shared time slot, drives ``run_due`` (booth held
so desk cannot fight ADB), waits for both captures to finish, then runs a Lab-1
label/verdict phase for min(session work, label_budget_min). Writes a full
report under ``indexes/FLEET_AUTONOMY_REPORT.*``.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ensure_data_layout
from .fleet_cycle import (
    cancel_stale_autonomy_jobs,
    label_sessions_scoped,
    new_cycle_id,
    stage_error,
    write_receipt,
)
from .fleet_node import machine_id

ET = ZoneInfo("America/New_York")

DEFAULT_PAIR = (
    {"channel_id": "FOX_NEWS_US", "instance_id": "Nougat32", "nav_route": "FOX_NEWS_US"},
    {"channel_id": "ESPN_US", "instance_id": "Nougat32_1", "nav_route": "ESPN_US"},
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _log(root: Path, row: dict[str, Any]) -> None:
    path = ensure_data_layout(root) / "work" / "logs" / "fleet_autonomy.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _clear_dump_circuit(instance_id: str, *, root: Path | None = None) -> None:
    from .ui_dump import _load_state, _save_state

    st = _load_state(root)
    row = (st.get("instances") or {}).setdefault(instance_id, {})
    row.update({"streak": 0, "circuit": "closed", "last_reason": "autonomy_test"})
    _save_state(st, root)


def book_dual_slot(
    *,
    start_delay_sec: float = 90.0,
    capture_minutes: float = 6.0,
    streams: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Insert two scheduled jobs + a recording_schedule booking for the slot."""
    from .recording_schedule import publish_recording_schedule, upsert_booking
    from .scheduler import add_job

    root = ensure_data_layout(root)
    pair = list(streams or DEFAULT_PAIR)
    start = _now() + timedelta(seconds=float(start_delay_sec))
    end = start + timedelta(minutes=float(capture_minutes))
    jobs: list[dict[str, Any]] = []
    for spec in pair:
        _clear_dump_circuit(str(spec["instance_id"]), root=root)
        job = add_job(
            source_kind="streamers",
            channel_id=str(spec["channel_id"]),
            start_at=start.isoformat(),
            minutes=float(capture_minutes),
            media="av",
            instance_id=str(spec["instance_id"]),
            label=f"autonomy:{spec['channel_id']}",
            apply_channel=False,
            detach=True,
            shortcut_id=str(spec["channel_id"]),
            open_via="nav",
            nav_route=str(spec.get("nav_route") or spec["channel_id"]),
            root=root,
        )
        jobs.append(job)

    booking = upsert_booking(
        {
            "start_et": start.astimezone(ET).isoformat(),
            "end_et": end.astimezone(ET).isoformat(),
            "stream_a": pair[0]["channel_id"],
            "stream_b": pair[1]["channel_id"] if len(pair) > 1 else "",
            "why": "fleet autonomy dual-stream test",
        },
        root=root,
    )
    try:
        publish_recording_schedule(root=root)
    except Exception as exc:  # noqa: BLE001
        booking = {**(booking if isinstance(booking, dict) else {}), "publish_error": str(exc)}

    out = {
        "ok": True,
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "capture_minutes": capture_minutes,
        "jobs": jobs,
        "booking": booking,
        "machine_id": machine_id(root),
    }
    _log(root, {"stage": "booked", **out})
    return out


def _job_snapshot(job_ids: list[str], *, root: Path) -> list[dict[str, Any]]:
    from .scheduler import list_jobs

    want = set(job_ids)
    rows = []
    for j in list_jobs(root):
        if str(j.get("job_id")) in want:
            rows.append(
                {
                    "job_id": j.get("job_id"),
                    "status": j.get("status"),
                    "channel_id": j.get("channel_id"),
                    "instance_id": j.get("instance_id"),
                    "session_id": j.get("session_id"),
                    "pid": j.get("pid"),
                    "last_error": j.get("last_error"),
                    "guide_open": j.get("guide_open"),
                    "started_utc": j.get("started_utc"),
                    "completed_utc": j.get("completed_utc"),
                }
            )
    return rows


def _session_done(session_id: str | None, *, root: Path, expected_minutes: float) -> dict[str, Any]:
    if not session_id:
        return {"done": False, "why": "no_session"}
    from .schedule_audit import inspect_session

    tape = inspect_session(session_id, root, expected_minutes=expected_minutes)
    checks = tape.get("checks") or {}
    sdir = Path(str(tape.get("session_dir") or (ensure_data_layout(root) / "authorized_sources" / session_id)))
    meta: dict[str, Any] = {}
    meta_path = sdir / "meta.json"
    if meta_path.is_file():
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                meta = raw
        except (OSError, json.JSONDecodeError):
            meta = {}
    meta_end = bool(meta.get("capture_utc_end"))
    audio_s = float(tape.get("audio_seconds") or 0)
    target = float(expected_minutes) * 60.0 * 0.85
    done = bool(meta_end) or audio_s >= target
    return {
        "done": done,
        "session_id": session_id,
        "audio_seconds": audio_s,
        "meta_end": meta_end,
        "checks": checks,
        "session_dir": str(sdir),
        "live_ok": tape.get("live_ok"),
    }


def _requeue_dump_dead(job_ids: list[str], *, root: Path) -> list[str]:
    """Reset dump_dead failures to scheduled so run_due can retry after heal."""
    from .scheduler import load_jobs, save_jobs

    data = load_jobs(root)
    want = set(job_ids)
    requeued: list[str] = []
    for job in data.get("jobs") or []:
        jid = str(job.get("job_id") or "")
        if jid not in want:
            continue
        if job.get("status") != "failed":
            continue
        err = str(job.get("last_error") or "")
        go = job.get("guide_open") if isinstance(job.get("guide_open"), dict) else {}
        place = str(go.get("place") or go.get("final_place") or "")
        retryable = {
            "dump_dead",
            "dump_dead_consecutive",
            "empty_hierarchy",
            "guide_rail_not_ready",
            "guide open failed",
        }
        if err not in retryable and place not in {"dump_dead", "guide_rail"}:
            # ok:false with no error still means open never landed the player
            if not (go.get("ok") is False and not go.get("skipped")):
                continue
        iid = str(job.get("instance_id") or "")
        if iid:
            _clear_dump_circuit(iid, root=root)
            try:
                from .fleet_pipeline import _ensure_nav_ready

                _ensure_nav_ready(iid, root=root)
            except Exception:  # noqa: BLE001
                pass
        job["status"] = "scheduled"
        job["last_error"] = None
        job["started_utc"] = None
        job["session_id"] = None
        job["pid"] = None
        job["guide_open"] = None
        requeued.append(jid)
    if requeued:
        save_jobs(data, root)
    return requeued


def drive_until_started(
    job_ids: list[str],
    *,
    root: Path,
    timeout_sec: float = 600.0,
    poll_sec: float = 15.0,
) -> dict[str, Any]:
    """Call run_due until both jobs have session_id or timeout."""
    from .scheduler import run_due

    t0 = time.monotonic()
    ticks: list[dict[str, Any]] = []
    dump_retries = 0
    # Pre-heal both instances before the first due tick.
    for row in _job_snapshot(job_ids, root=root):
        iid = str(row.get("instance_id") or "")
        if not iid:
            continue
        _clear_dump_circuit(iid, root=root)
        try:
            from .fleet_pipeline import _ensure_nav_ready

            _ensure_nav_ready(iid, root=root)
        except Exception:  # noqa: BLE001
            pass
    while time.monotonic() - t0 < timeout_sec:
        # Clear circuits before each attempt — fullscreen leftovers trip dump_dead.
        for row in _job_snapshot(job_ids, root=root):
            if row.get("instance_id"):
                _clear_dump_circuit(str(row["instance_id"]), root=root)
        # Booth is held by the autonomy runner so desk will not ADB-fight;
        # ignore_hold lets these booked jobs start under that booth.
        due = run_due(root=root, execute=True, ignore_hold=True)
        snap = _job_snapshot(job_ids, root=root)
        ticks.append({"utc": _now_iso(), "due": {"started": due.get("started"), "failed": due.get("failed"), "skipped": due.get("skipped")}, "jobs": snap})
        if all(r.get("session_id") for r in snap) and len(snap) == len(job_ids):
            return {"ok": True, "ticks": ticks, "jobs": snap}
        failed = [r for r in snap if r.get("status") == "failed"]
        if failed:
            requeued = _requeue_dump_dead(job_ids, root=root)
            if requeued and dump_retries < 3:
                dump_retries += 1
                ticks.append({"utc": _now_iso(), "requeued_dump_dead": requeued, "attempt": dump_retries})
                time.sleep(poll_sec)
                continue
            return {"ok": False, "ticks": ticks, "jobs": snap, "why": "job_failed"}
        time.sleep(poll_sec)
    return {"ok": False, "ticks": ticks, "jobs": _job_snapshot(job_ids, root=root), "why": "start_timeout"}


def wait_captures_done(
    job_ids: list[str],
    *,
    root: Path,
    capture_minutes: float,
    timeout_sec: float | None = None,
    poll_sec: float = 20.0,
) -> dict[str, Any]:
    timeout = float(timeout_sec if timeout_sec is not None else (capture_minutes * 60.0 + 240.0))
    t0 = time.monotonic()
    last: list[dict[str, Any]] = []
    while time.monotonic() - t0 < timeout:
        snap = _job_snapshot(job_ids, root=root)
        statuses = []
        all_done = True
        for row in snap:
            st = _session_done(row.get("session_id"), root=root, expected_minutes=capture_minutes)
            statuses.append({**row, "capture": st})
            if not st.get("done"):
                all_done = False
        last = statuses
        if all_done and len(statuses) == len(job_ids):
            return {"ok": True, "jobs": statuses, "wait_sec": round(time.monotonic() - t0, 1)}
        time.sleep(poll_sec)
    return {"ok": False, "jobs": last, "why": "capture_timeout", "wait_sec": round(time.monotonic() - t0, 1)}


def label_phase(
    session_ids: list[str],
    *,
    root: Path,
    label_budget_min: float = 10.0,
    capture_minutes: float = 6.0,
    full_vision: bool | None = None,
    hop_s: float = 30.0,
) -> dict[str, Any]:
    """Scoped Lab-1 label: analyze → farm import → prepare → verdict on these ids only."""
    return label_sessions_scoped(
        session_ids,
        root=root,
        label_budget_min=label_budget_min,
        capture_minutes=capture_minutes,
        run_verdict=True,
        full_vision=full_vision,
        hop_s=hop_s,
    )


def write_report(report: dict[str, Any], *, root: Path) -> dict[str, str]:
    """Persist FleetCycleReceipt (+ legacy FLEET_AUTONOMY_REPORT.* names)."""
    return write_receipt(report, root=root)


def run_autonomy_test(
    *,
    start_delay_sec: float = 90.0,
    capture_minutes: float = 6.0,
    label_budget_min: float = 10.0,
    full_vision: bool | None = None,
    hop_s: float = 30.0,
    root: Path | None = None,
) -> dict[str, Any]:
    from .capture_pause import set_paused

    root = ensure_data_layout(root)
    cycle_id = new_cycle_id()
    errors: list[dict[str, Any]] = []
    stale = cancel_stale_autonomy_jobs(root=root)
    # Booth: we own ADB via run_due; desk must not fight.
    booth = set_paused(
        True,
        booth=True,
        why="fleet autonomy dual-stream schedule test",
        ttl_minutes=180,
        root=root,
    )

    book = book_dual_slot(
        start_delay_sec=start_delay_sec,
        capture_minutes=capture_minutes,
        root=root,
    )
    job_ids = [str(j["job_id"]) for j in book.get("jobs") or []]

    # Wait until start time, then drive run_due
    start_at = datetime.fromisoformat(str(book["start_utc"]))
    while _now() < start_at:
        time.sleep(min(5.0, max(0.5, (start_at - _now()).total_seconds())))

    started = drive_until_started(job_ids, root=root, timeout_sec=900.0)
    if not started.get("ok"):
        errors.append(
            stage_error(
                "drive",
                str(started.get("why") or "start_failed"),
                detail="run_due did not start both sessions",
                retryable=str(started.get("why")) in {"start_timeout", "job_failed"},
            )
        )

    captures: dict[str, Any] = {"ok": False, "jobs": []}
    if started.get("ok"):
        captures = wait_captures_done(
            job_ids,
            root=root,
            capture_minutes=capture_minutes,
        )
        if not captures.get("ok"):
            errors.append(
                stage_error(
                    "capture_wait",
                    str(captures.get("why") or "capture_failed"),
                    detail="sessions did not reach audio/meta_end target",
                    retryable=True,
                )
            )

    session_ids = [
        str(r.get("session_id"))
        for r in (captures.get("jobs") or started.get("jobs") or [])
        if r.get("session_id")
    ]

    # Label phase: keep booth (no new TV) while Lab-1 labels these sessions only.
    label = label_phase(
        session_ids,
        root=root,
        label_budget_min=label_budget_min,
        capture_minutes=capture_minutes,
        full_vision=full_vision,
        hop_s=hop_s,
    )
    if not label.get("ok"):
        errors.append(
            stage_error(
                "label",
                "label_incomplete",
                detail="analyze/import/prepare failed for one or more sessions",
                retryable=True,
            )
        )
    for e in label.get("errors") or []:
        if isinstance(e, dict):
            errors.append(e)

    # Release booth
    cleared = set_paused(False, root=root)

    capture_ok = bool(started.get("ok")) and bool(captures.get("ok"))
    label_ok = bool(label.get("ok"))
    report = {
        "ok": capture_ok and label_ok,
        "capture_ok": capture_ok,
        "label_ok": label_ok,
        "cycle_id": cycle_id,
        "utc": _now_iso(),
        "machine_id": machine_id(root),
        "label_budget_min": label_budget_min,
        "stale_cancelled": stale,
        "booth": booth,
        "book": book,
        "drive": started,
        "start": started,  # legacy alias
        "capture_wait": captures,
        "label": label,
        "booth_cleared": cleared,
        "errors": errors,
        "session_ids": session_ids,
    }
    paths = write_report(report, root=root)
    report["report_paths"] = paths
    _log(
        root,
        {
            "stage": "report",
            "ok": report["ok"],
            "capture_ok": capture_ok,
            "label_ok": label_ok,
            "cycle_id": cycle_id,
            "paths": paths,
            "errors": errors,
        },
    )
    return report


def _reexec_with_venv_if_needed() -> None:
    """Acoustic head needs torch — prefer repo .venv over system Python."""
    import os
    import sys
    from pathlib import Path

    if os.environ.get("OHUSH_SKIP_VENV_REEXEC") == "1":
        return
    try:
        import torch  # noqa: F401

        return
    except ImportError:
        pass
    repo = Path(__file__).resolve().parents[2]
    venv_py = repo / ".venv" / "Scripts" / "python.exe"
    if not venv_py.is_file():
        venv_py = repo / ".venv" / "bin" / "python"
    if not venv_py.is_file():
        return
    if Path(sys.executable).resolve() == venv_py.resolve():
        return
    os.environ["OHUSH_SKIP_VENV_REEXEC"] = "1"
    os.execv(str(venv_py), [str(venv_py), "-m", "tools.windows_lab.fleet_autonomy_test", *sys.argv[1:]])


def main(argv: list[str] | None = None) -> int:
    _reexec_with_venv_if_needed()
    p = argparse.ArgumentParser(description="Dual-stream schedule autonomy test")
    p.add_argument("--delay-sec", type=float, default=90.0, help="Seconds until slot starts")
    p.add_argument("--capture-minutes", type=float, default=6.0)
    p.add_argument(
        "--label-budget-min",
        type=float,
        default=10.0,
        help="Max Lab-1 label/verdict wall minutes after captures (or finish sooner)",
    )
    p.add_argument("--book-only", action="store_true", help="Only insert jobs/booking")
    p.add_argument(
        "--full-vision",
        action="store_true",
        help="Force qwen2.5vl hops on scoped takes (needs Ollama)",
    )
    p.add_argument(
        "--no-vision",
        action="store_true",
        help="Skip VL; prepare + acoustic/consensus only (fast soak)",
    )
    p.add_argument("--hop-s", type=float, default=30.0, help="Vision/acoustic hop seconds")
    p.add_argument(
        "--cycles",
        type=int,
        default=1,
        help="Repeat full autonomy cycle N times (soak)",
    )
    args = p.parse_args(argv)
    if args.book_only:
        out = book_dual_slot(
            start_delay_sec=args.delay_sec,
            capture_minutes=args.capture_minutes,
        )
        print(json.dumps(out, indent=2, default=str))
        return 0
    if args.full_vision and args.no_vision:
        print(json.dumps({"ok": False, "error": "use only one of --full-vision / --no-vision"}))
        return 2
    vision: bool | None = True if args.full_vision else False if args.no_vision else None
    results: list[dict[str, Any]] = []
    n = max(1, int(args.cycles))
    last: dict[str, Any] = {}
    for i in range(n):
        print(json.dumps({"soak_cycle": i + 1, "of": n}), flush=True)
        if i > 0:
            # Prior cycle leaves fullscreen players — heal before next book/open.
            try:
                from .capture_pause import set_paused
                from .fleet_pipeline import _ensure_nav_ready
                from .instances import adb, get_instance, launch_bluestacks, wait_for_adb

                set_paused(False)
                for iid in ("Nougat32", "Nougat32_1"):
                    inst = get_instance(iid)
                    launch_bluestacks(inst, launch_app=True)
                    wait_for_adb(inst, seconds=40)
                    adb(inst, ["shell", "input", "keyevent", "4"], timeout=10)
                    time.sleep(1.0)
                    _ensure_nav_ready(iid)
                print(json.dumps({"inter_cycle_heal": True, "after": i}), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(json.dumps({"inter_cycle_heal_error": str(exc)}), flush=True)
        last = run_autonomy_test(
            start_delay_sec=args.delay_sec if i == 0 else min(45.0, float(args.delay_sec)),
            capture_minutes=args.capture_minutes,
            label_budget_min=args.label_budget_min,
            full_vision=vision,
            hop_s=float(args.hop_s),
        )
        results.append(
            {
                "i": i + 1,
                "ok": last.get("ok"),
                "capture_ok": last.get("capture_ok"),
                "label_ok": last.get("label_ok"),
                "cycle_id": last.get("cycle_id"),
                "session_ids": last.get("session_ids"),
                "errors": last.get("errors"),
                "vision": ((last.get("label") or {}).get("verdict") or {}).get("vision"),
            }
        )
        if not last.get("capture_ok"):
            break
    if n == 1:
        print(json.dumps(last, indent=2, default=str))
        return 0 if last.get("ok") else 1
    summary = {
        "ok": all(r.get("ok") for r in results) and len(results) == n,
        "cycles": results,
        "n": len(results),
        "wanted": n,
    }
    print(json.dumps(summary, indent=2, default=str))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
