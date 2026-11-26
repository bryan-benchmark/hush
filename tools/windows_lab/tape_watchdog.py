"""1-minute tape watchdog — outcome check, not ADB doctor.

IF must_record (or schedule do_record during live preempt):
  each enabled streamers box must have advancing audio.
  IF not → seat_agent (same prove-then-cutover as desk).
IF gap / schedule_unmet persists ≥10 minutes (same failure) → email.

Desk also runs every 1 minute (board-first open+tape). Emails stay at 10m
same-failure so the faster cron does not spam.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir
from .coverage_farm import indexes_dir

SCOREBOARD_JSON = "RECORD_SCOREBOARD.json"
SCOREBOARD_MD = "RECORD_SCOREBOARD.md"
STATE_JSON = "tape_watchdog_state.json"
# 1-min ticks → email only after ~10 minutes of the same failure.
GAP_STREAK_ALERT = 10
SCHEDULE_FAIL_STREAK_ALERT = 10


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _python() -> Path:
    venv = _repo_root() / ".venv" / "Scripts" / "python.exe"
    return venv if venv.is_file() else Path(sys.executable)


def scoreboard_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / SCOREBOARD_JSON


def scoreboard_md_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / SCOREBOARD_MD


def state_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / STATE_JSON


def _load_state(root: Path | None = None) -> dict[str, Any]:
    path = state_path(root)
    if not path.is_file():
        return {"gap_streak": 0}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"gap_streak": 0}
    except (OSError, json.JSONDecodeError):
        return {"gap_streak": 0}


def _save_state(state: dict[str, Any], root: Path | None = None) -> None:
    path = state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _enabled_streamers(root: Path) -> list[str]:
    from .instances import list_instances

    out: list[str] = []
    for row in list_instances(root) or []:
        if not row.get("enabled", True):
            continue
        if str(row.get("source_kind") or "streamers") not in ("streamers", ""):
            continue
        iid = str(row.get("id") or "")
        if iid:
            out.append(iid)
    return out


def evaluate_tape_health(
    *,
    root: Path | None = None,
    max_streams: int | None = None,
) -> dict[str, Any]:
    """Compute expected vs live audio sessions (no ADB)."""
    from .farm_loop import lock_audio_still_capturing, schedule_window
    from .locks import get_lock
    from .record_policy import evaluate_record_policy

    root = ensure_data_layout(root)
    pol = evaluate_record_policy(root=root)
    sched = schedule_window(root=root)
    want = bool(pol.get("must_record")) or bool(sched.get("do_record"))
    # Password exception / label window with no preempt → expect 0.
    if pol.get("exception") and not pol.get("must_record"):
        want = False
    if pol.get("label_window") and not sched.get("do_record"):
        want = False

    try:
        from .desk_orchestrator import _desk_max_streams

        cap = int(max_streams if max_streams is not None else _desk_max_streams())
    except Exception:
        cap = int(max_streams or 2)

    enabled = _enabled_streamers(root)
    expected_n = min(cap, len(enabled)) if want else 0

    rows: list[dict[str, Any]] = []
    live_n = 0
    from .stream_health import full_live_status

    schedule_unmet_n = 0
    for iid in enabled[:cap] if want else enabled:
        # Tape gap = lock+audio+picture only. Schedule is a separate metric.
        st = full_live_status(iid, root=root, require_correct_channel=False)
        live = bool(st.get("tape_live") if "tape_live" in st else st.get("live"))
        if live:
            live_n += 1
        if bool(st.get("schedule_unmet")):
            schedule_unmet_n += 1
        rows.append(
            {
                "instance_id": iid,
                "live": live,
                "why": st.get("why"),
                "session_id": st.get("session_id"),
                "picture_frozen": not bool(st.get("picture_ok")),
                "freeze_age_s": st.get("freeze_age_s"),
                "audio_ok": st.get("audio_ok"),
                "picture_ok": st.get("picture_ok"),
                "channel_ok": st.get("channel_ok"),
                "schedule_ok": st.get("schedule_ok"),
                "schedule_unmet": st.get("schedule_unmet"),
                "channel_id": st.get("channel_id"),
            }
        )

    gap = max(0, expected_n - live_n)
    return {
        "ok": True,
        "utc": _now_iso(),
        "want_record": want,
        "must_record": bool(pol.get("must_record")),
        "label_window": bool(pol.get("label_window")),
        "policy_why": pol.get("why"),
        "schedule_mode": sched.get("mode"),
        "expected_sessions": expected_n,
        "live_sessions": live_n if want else sum(1 for r in rows if r["live"]),
        "gap": gap,
        "schedule_unmet": schedule_unmet_n,
        "instances": rows,
        "max_streams": cap,
    }


def _watchdog_lock_path(root: Path) -> Path:
    return farm_dir(root) / "tape_watchdog.lock"


def acquire_watchdog_lock(root: Path | None = None) -> tuple[bool, dict[str, Any]]:
    """Single-flight — overlapping Task Scheduler ticks were killing each other."""
    import time

    root = ensure_data_layout(root)
    path = _watchdog_lock_path(root)
    now = time.time()
    stale_s = float(os.environ.get("OHUSH_WATCHDOG_LOCK_STALE_S") or 120.0)
    if path.is_file():
        try:
            cur = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
        pid = int(cur.get("pid") or 0)
        hb = float(cur.get("heartbeat_unix") or cur.get("started_unix") or 0)
        alive = False
        if pid:
            try:
                from .pipeline_lease import _pid_alive

                alive = bool(_pid_alive(pid))
            except Exception:
                alive = False
        if alive and (now - hb) < stale_s:
            return False, {"error": "watchdog_busy", "holder": cur}
        try:
            path.unlink(missing_ok=True)  # type: ignore[call-arg]
        except TypeError:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
    row = {
        "pid": os.getpid(),
        "started_unix": now,
        "started_utc": _now_iso(),
        "heartbeat_unix": now,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, indent=2), encoding="utf-8")
    return True, row


def release_watchdog_lock(root: Path | None = None) -> None:
    root = ensure_data_layout(root)
    path = _watchdog_lock_path(root)
    try:
        if path.is_file():
            cur = json.loads(path.read_text(encoding="utf-8"))
            if int(cur.get("pid") or 0) in {0, os.getpid()}:
                path.unlink(missing_ok=True)  # type: ignore[call-arg]
    except Exception:
        try:
            path.unlink(missing_ok=True)  # type: ignore[call-arg]
        except Exception:
            pass


def ensure_tape(
    *,
    root: Path | None = None,
    minutes: float = 20.0,
    start_missing: bool = True,
) -> dict[str, Any]:
    """Watchdog tick: scoreboard + start missing takes when tape is owed."""
    from .farm_loop import lock_audio_still_capturing, start_on_air_record
    from .locks import get_lock
    from .record_policy import evaluate_record_policy

    root = ensure_data_layout(root)
    got, lock_info = acquire_watchdog_lock(root)
    if not got:
        health = evaluate_tape_health(root=root)
        health["skipped"] = True
        health["reason"] = "watchdog_busy"
        health["lock"] = lock_info
        health["started"] = []
        health["skipped_rows"] = [{"why": "watchdog_busy"}]
        return health
    try:
        return _ensure_tape_body(
            root=root, minutes=minutes, start_missing=start_missing
        )
    finally:
        release_watchdog_lock(root)


def _ensure_tape_body(
    *,
    root: Path,
    minutes: float = 20.0,
    start_missing: bool = True,
) -> dict[str, Any]:
    from .farm_loop import lock_audio_still_capturing, schedule_window, start_on_air_record
    from .locks import get_lock
    from .record_policy import evaluate_record_policy

    # Overnight: stop fighting Streamers and keep the label worker alive even
    # when desk is hung / IgnoreNew'd (Nov 26 miss: freeze probes 02–05, label 0).
    sched = schedule_window(root=root)
    overnight = str(sched.get("mode") or "").startswith("overnight") and not bool(
        sched.get("do_record")
    )
    if overnight:
        try:
            from .capture_pause import is_paused

            pause = is_paused(root)
        except Exception:
            pause = {"active": False, "booth": False}
        label_row: dict[str, Any] = {"ok": False, "skipped": True}
        if not (pause.get("active") and pause.get("booth")):
            try:
                from .farm_ops import ensure_overnight_label_running

                label_row = ensure_overnight_label_running(
                    root,
                    sched=sched,
                    booth=False,
                    source="tape_watchdog",
                )
            except Exception as exc:  # noqa: BLE001
                label_row = {"ok": False, "error": str(exc)}
        health = evaluate_tape_health(root=root)
        health["overnight_label"] = label_row
        health["started"] = []
        health["skipped_rows"] = [{"why": "overnight_label_window"}]
        health["hands_off"] = True
        return health

    # Fresh freeze probe so scoreboard isn't blind between desk ticks.
    try:
        from .desk_freeze import run_desk_freeze_gate

        for iid in _enabled_streamers(root)[:4]:
            run_desk_freeze_gate(iid, root=root, allow_recover=False)
    except Exception:
        pass
    health = evaluate_tape_health(root=root)
    started: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    # Booth with valid password exception → do not start.
    try:
        from .capture_pause import is_paused

        pause = is_paused(root)
    except Exception:
        pause = {"active": False, "booth": False}

    pol = evaluate_record_policy(root=root)
    if pause.get("active") and pause.get("booth") and (
        pol.get("exception") or pol.get("label_window")
    ):
        health["skipped_booth"] = True
        start_missing = False

    # Seat agent owns dark + schedule_unmet (same prove-then-cutover as desk).
    need_reconcile = bool(start_missing) and bool(health.get("want_record")) and (
        int(health.get("gap") or 0) > 0 or int(health.get("schedule_unmet") or 0) > 0
    )
    if need_reconcile:
        from .seat_agent import reconcile_seat

        for row in health.get("instances") or []:
            iid = str(row.get("instance_id") or "")
            if not iid:
                continue
            tape_ok = bool(row.get("live"))
            unmet = bool(row.get("schedule_unmet"))
            if tape_ok and not unmet:
                skipped.append({"instance_id": iid, "why": "full_live"})
                continue
            try:
                from .pipeline_lease import lease_held, reclaim_hung_lease

                held = lease_held(iid, root=root)
                if held.get("held"):
                    stolen = reclaim_hung_lease(iid, root=root)
                    if stolen.get("reclaimed"):
                        skipped.append(
                            {
                                "instance_id": iid,
                                "why": f"lease_reclaimed:{stolen.get('age_s')}s",
                            }
                        )
                        held = lease_held(iid, root=root)
                if held.get("held"):
                    skipped.append(
                        {
                            "instance_id": iid,
                            "why": f"lease:{held.get('owner')}:{held.get('purpose')}",
                        }
                    )
                    continue
            except Exception:
                pass
            lock = get_lock("streamers", iid, root=root)
            lock_sid = str((lock or {}).get("session_id") or "")
            if lock_sid.startswith("starting_"):
                skipped.append({"instance_id": iid, "why": "starting_lock"})
                continue
            # Keep watchdog single-flight lock fresh across long seat opens.
            try:
                path = _watchdog_lock_path(root)
                if path.is_file():
                    cur = json.loads(path.read_text(encoding="utf-8"))
                    if int(cur.get("pid") or 0) == os.getpid():
                        cur["heartbeat_unix"] = time.time()
                        path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
            except Exception:
                pass
            try:
                out = reconcile_seat(
                    iid,
                    root=root,
                    minutes=minutes,
                    want_record=True,
                    allow_freeze_restart=True,
                )
                started.append(
                    {
                        "instance_id": iid,
                        "ok": bool(out.get("ok")),
                        "channel_id": out.get("want"),
                        "action": out.get("action"),
                        "session_id": (out.get("started") or {}).get("session_id")
                        or out.get("session_id"),
                        "pid": (out.get("started") or {}).get("pid"),
                        "error": out.get("reason") or out.get("error"),
                        "via": "seat_agent",
                        "skipped": out.get("skipped"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                skipped.append({"instance_id": iid, "why": f"seat_agent:{exc}"})

    # Recompute after starts
    after = evaluate_tape_health(root=root)
    state = _load_state(root)
    if after.get("want_record") and int(after.get("gap") or 0) > 0:
        state["gap_streak"] = int(state.get("gap_streak") or 0) + 1
    else:
        state["gap_streak"] = 0
    # Every minute off-board = fail streak (schedule identity, not just tape count).
    if after.get("want_record") and int(after.get("schedule_unmet") or 0) > 0:
        state["schedule_fail_streak"] = int(state.get("schedule_fail_streak") or 0) + 1
    else:
        state["schedule_fail_streak"] = 0
    state["updated_utc"] = _now_iso()
    state["last_gap"] = after.get("gap")
    state["last_schedule_unmet"] = after.get("schedule_unmet")
    _save_state(state, root)
    # Minute audit: flat checks so off-schedule never looks "quiet OK".
    try:
        checks = []
        for r in after.get("instances") or []:
            if not isinstance(r, dict):
                continue
            iid = str(r.get("instance_id") or "")
            checks.append(
                {
                    "id": f"tape:{iid}",
                    "ok": bool(r.get("live")) or not after.get("want_record"),
                    "detail": r.get("why"),
                }
            )
            checks.append(
                {
                    "id": f"schedule:{iid}",
                    "ok": (not after.get("want_record"))
                    or not bool(r.get("schedule_unmet")),
                    "detail": {
                        "channel_ok": r.get("channel_ok"),
                        "channel_id": r.get("channel_id"),
                        "schedule_ok": r.get("schedule_ok"),
                    },
                }
            )
        fails = [c["id"] for c in checks if not c.get("ok")]
        audit = {
            "utc": _now_iso(),
            "source": "tape_watchdog",
            "ok": len(fails) == 0,
            "fail_n": len(fails),
            "fails": fails,
            "gap": after.get("gap"),
            "gap_streak": state.get("gap_streak"),
            "schedule_unmet": after.get("schedule_unmet"),
            "schedule_fail_streak": state.get("schedule_fail_streak"),
            "checks": checks,
        }
        ap = root / "indexes" / "MINUTE_CHECKS.jsonl"
        ap.parent.mkdir(parents=True, exist_ok=True)
        with ap.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit, default=str) + "\n")
        (root / "indexes" / "MINUTE_CHECKS.md").write_text(
            "\n".join(
                [
                    "# Minute checks (tape watchdog)",
                    "",
                    f"Checked `{audit['utc']}` · **{'PASS' if audit['ok'] else 'FAIL'}** · "
                    f"fails={audit['fail_n']} · schedule_fail_streak={audit['schedule_fail_streak']}",
                    "",
                    "| Check | OK | Detail |",
                    "|---|---|---|",
                    *[
                        f"| `{c['id']}` | {'✅' if c.get('ok') else '❌'} | "
                        f"{json.dumps(c.get('detail'), default=str)[:100]} |"
                        for c in checks
                    ],
                    "",
                ]
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        after["minute_checks_error"] = str(exc)

    # Email only after ~10 minutes of the *same* failure (1-min ticks).
    alerted = False
    streak = int(state.get("gap_streak") or 0)
    sched_streak = int(state.get("schedule_fail_streak") or 0)
    prev_alerted_streak = int(state.get("last_alerted_streak") or 0)
    prev_alerted_sched = int(state.get("last_alerted_schedule_streak") or 0)
    if (
        streak >= GAP_STREAK_ALERT
        and after.get("want_record")
        and streak != prev_alerted_streak
    ):
        try:
            from .notify import notify

            notify(
                "tape_gap",
                detail=(
                    f"expected {after.get('expected_sessions')} live sessions, "
                    f"have {after.get('live_sessions')} "
                    f"(gap_streak={streak}m)"
                ),
                dedupe_key="tape_gap",
                force=False,
                root=root,
            )
            alerted = True
            state["last_alerted_streak"] = streak
            _save_state(state, root)
        except Exception as exc:  # noqa: BLE001
            after["notify_error"] = str(exc)
    if (
        sched_streak >= SCHEDULE_FAIL_STREAK_ALERT
        and after.get("want_record")
        and sched_streak != prev_alerted_sched
        and int(after.get("schedule_unmet") or 0) > 0
    ):
        try:
            from .notify import notify

            notify(
                "tape_gap",
                detail=(
                    f"schedule unmet on {after.get('schedule_unmet')} seat(s) "
                    f"for {sched_streak}m (board channel not on glass)"
                ),
                dedupe_key="schedule_unmet",
                force=False,
                root=root,
            )
            alerted = True
            state["last_alerted_schedule_streak"] = sched_streak
            _save_state(state, root)
        except Exception as exc:  # noqa: BLE001
            after["notify_schedule_error"] = str(exc)
    if streak == 0 and prev_alerted_streak:
        state["last_alerted_streak"] = 0
        _save_state(state, root)
    if sched_streak == 0 and prev_alerted_sched:
        state["last_alerted_schedule_streak"] = 0
        _save_state(state, root)

    board = {
        **after,
        "started": started,
        "skipped": skipped,
        "gap_streak": state.get("gap_streak"),
        "alerted": alerted,
    }
    scoreboard_path(root).write_text(json.dumps(board, indent=2) + "\n", encoding="utf-8")
    scoreboard_md_path(root).write_text(
        "\n".join(
            [
                "# Record scoreboard",
                "",
                f"Checked `{board.get('utc')}`",
                "",
                f"- want_record: **{board.get('want_record')}** ({board.get('policy_why')})",
                f"- expected live: **{board.get('expected_sessions')}**",
                f"- actual live: **{board.get('live_sessions')}**",
                f"- gap: **{board.get('gap')}** (streak {board.get('gap_streak')})",
                f"- schedule: `{board.get('schedule_mode')}`",
                "",
                "## Instances",
                "",
                *[
                    f"- `{r.get('instance_id')}` live={r.get('live')} — {r.get('why')}"
                    for r in (board.get("instances") or [])
                ],
                "",
                "## Watchdog starts",
                "",
                *(
                    [
                        f"- `{s.get('instance_id')}` ok={s.get('ok')} ch={s.get('channel_id')} "
                        f"err={s.get('error')}"
                        for s in started
                    ]
                    or ["- (none)"]
                ),
                "",
            ]
        ),
        encoding="utf-8",
    )
    try:
        from .farm_ops import emit

        emit(
            "tape_watchdog",
            detail=f"gap={board.get('gap')} live={board.get('live_sessions')}/{board.get('expected_sessions')}",
            ok=int(board.get("gap") or 0) == 0 or not board.get("want_record"),
            extra={
                "gap": board.get("gap"),
                "gap_streak": board.get("gap_streak"),
                "started_n": len(started),
                "alerted": alerted,
            },
            root=root,
        )
    except Exception:
        pass
    return board


def install_task(
    *,
    minutes: int = 1,
    register: bool = False,
    repo: Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    repo = repo or _repo_root()
    root = ensure_data_layout(root)
    farm = farm_dir(root)
    farm.mkdir(parents=True, exist_ok=True)
    (root / "work" / "logs").mkdir(parents=True, exist_ok=True)
    py = _python()
    wrapper = farm / "run_tape_watchdog.cmd"
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f"set OHUSH_DATA_ROOT={root}",
                f"cd /d {repo}",
                f'"{py}" -m tools.windows_lab.tape_watchdog tick >> "{root}\\work\\logs\\tape_watchdog.log" 2>&1',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    hidden = farm / "run_tape_watchdog_hidden.vbs"
    hidden.write_text(
        "\r\n".join(
            [
                "' Hidden tape watchdog - no console flash",
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.Run "cmd /c ""{wrapper}""", 0, True',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    ps1 = farm / "register_tape_watchdog.ps1"
    ps1.write_text(
        f"""# OHush 1-min tape watchdog (start missing takes; no ADB dump)
$ErrorActionPreference = "Stop"
$taskName = "OHushTapeWatchdog"
$hidden = {json.dumps(str(hidden))}
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$hidden`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {int(minutes)}) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew -Hidden
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Output "Registered $taskName every {int(minutes)} min"
""",
        encoding="utf-8",
    )
    registered = None
    if register:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        registered = {
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "").strip(),
            "stderr": (completed.stderr or "").strip(),
        }
    return {
        "ok": True,
        "wrapper": str(wrapper),
        "script": str(ps1),
        "minutes": minutes,
        "registered": registered,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="1-min tape watchdog + scoreboard")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="Check expected vs live; start missing takes")
    sub.add_parser("status", help="Scoreboard only (no starts)")
    i = sub.add_parser("install-task", help="Register 1-min Task Scheduler job")
    i.add_argument("--minutes", type=int, default=1)
    i.add_argument("--register", action="store_true")
    args = p.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(evaluate_tape_health(), indent=2, default=str))
        return 0
    if args.cmd == "tick":
        print(json.dumps(ensure_tape(), indent=2, default=str))
        return 0
    if args.cmd == "install-task":
        out = install_task(minutes=args.minutes, register=args.register)
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok") else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
