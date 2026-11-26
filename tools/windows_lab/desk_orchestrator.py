"""Desk cron — open-model + subroutines orchestrate the Streamers farm.

Runs on Task Scheduler (no Cursor). Each tick:

1. Acquire **single-flight desk lock** (never stack ticks / crash the box)
2. Preflight resource gates (RAM / disk / HD-Player count / CPU)
3. ``windows layout`` (machine pref ``left_stack``) — left column, Cursor keeps right
4. Publish board → materialize jobs
5. **Board first:** seat_agent open+tape for each enabled player (named want, no CONTINUE filler)
6. Chores after seats: unique (board-channel only), heartbeat probe, todos
7. Write ``DESK.md`` board + ``desk_orchestrator.jsonl``

Guide catalog walks only in the 02:00–06:00 ET label window (weekly).

Safety rails (checks & balances):
- One desk tick at a time (PID lock + heartbeat; stale lock reclaim)
- Task Scheduler ``MultipleInstances IgnoreNew``
- Cap streams / recoveries / vision calls per tick
- Skip record/recover under RAM or disk pressure
- Never start a new take while instance capture lock held
- Refuse start if another desk python is already running (lock holder: warn only)

Env:
  OHUSH_VISION=1 — moondream when frames uncertain
  OHUSH_DESK_MAX_STREAMS — fallback only if farm/desk_limits.json missing (capacity probe writes JSON)
  OHUSH_DESK_LOCK_STALE_SEC=900 — reclaim lock if prior tick died
  OHUSH_DESK_MIN_RAM_GB=4 — skip heavy work below this free RAM (align farm record)
  OHUSH_DESK_MIN_RAM_VISION_GB — Ollama vision floor (default 6; never 0)
  On RAM survival: soft-recycle BlueStacks, then Windows reboot if still starved
  (requires host_reboot windows_reboot=true + Autologon).
  OHUSH_DESK_MIN_DISK_GB=20 — skip new records below this free disk
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir
from .farm_loop import (
    DEFAULT_MINUTES,
    identity_on_air_health,
    schedule_window,
    spawn_verdict_worker,
    start_on_air_record,
)
from .farm_resources import memory_snapshot
from .instances import list_instances
from .locks import get_lock
from .streamers_lag import CLEAN_CONCURRENT


def _desk_max_streams() -> int:
    """``farm/desk_limits.json`` (progressive capacity) is authoritative.

    Env ``OHUSH_DESK_MAX_STREAMS`` is only a fallback when the JSON file is
    missing — a stale setx must not block raising the desk after a clean probe.
    """
    try:
        path = farm_dir() / "desk_limits.json"
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return int(data.get("OHUSH_DESK_MAX_STREAMS") or CLEAN_CONCURRENT)
    except Exception:  # noqa: BLE001
        pass
    env = os.environ.get("OHUSH_DESK_MAX_STREAMS")
    if env:
        try:
            return int(env)
        except ValueError:
            pass
    return int(CLEAN_CONCURRENT)


# Do not freeze DESK_MAX at import — re-read farm/desk_limits.json every tick.
LOCK_STALE_SEC = float(os.environ.get("OHUSH_DESK_LOCK_STALE_SEC") or 900)
# Soft stale: reported on the board. Hung: alive PID + no heartbeat past this
# → kill+reclaim (open timeout used to wedge the farm for the full 2h task kill).
HB_STALE_SEC = float(os.environ.get("OHUSH_DESK_HB_STALE_SEC") or 90)
# Hung desk must not wedge the farm for a full cron interval.
HB_HUNG_SEC = float(os.environ.get("OHUSH_DESK_HB_HUNG_SEC") or 90)
MIN_RAM_GB = float(os.environ.get("OHUSH_DESK_MIN_RAM_GB") or 4.0)
MIN_DISK_GB = float(os.environ.get("OHUSH_DESK_MIN_DISK_GB") or 20.0)
MAX_RECOVERIES_PER_TICK = int(os.environ.get("OHUSH_DESK_MAX_RECOVERIES") or 2)
MAX_VISION_PER_TICK = int(os.environ.get("OHUSH_DESK_MAX_VISION") or 2)
MAX_HD_PLAYERS = int(os.environ.get("OHUSH_DESK_MAX_HD_PLAYERS") or 8)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _python() -> Path:
    venv = _repo_root() / ".venv" / "Scripts" / "python.exe"
    return venv if venv.is_file() else Path(sys.executable)


def log_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "desk_orchestrator.jsonl"


def board_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "DESK.md"


# 1-min desk → email only after this many consecutive same-failure ticks.
DESK_NOTIFY_STREAK_MIN = 10


def _desk_notify_state_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "desk_notify_streak.json"


def _bump_desk_notify_streak(
    kind: str,
    *,
    active: bool,
    root: Path | None = None,
) -> dict[str, Any]:
    """Track consecutive 1-min desk failures; email only at DESK_NOTIFY_STREAK_MIN."""
    path = _desk_notify_state_path(root)
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    row = dict(state.get(kind) or {})
    if active:
        n = int(row.get("streak") or 0) + 1
    else:
        n = 0
        row["last_alerted_streak"] = 0
    row["streak"] = n
    row["updated_utc"] = datetime.now(timezone.utc).isoformat()
    state[kind] = row
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    last_alerted = int(row.get("last_alerted_streak") or 0)
    return {
        "streak": n,
        "should_email": bool(
            active and n >= DESK_NOTIFY_STREAK_MIN and n != last_alerted
        ),
        "last_alerted_streak": last_alerted,
    }


def _mark_desk_notify_sent(kind: str, streak: int, *, root: Path | None = None) -> None:
    path = _desk_notify_state_path(root)
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    row = dict(state.get(kind) or {})
    row["streak"] = int(row.get("streak") or streak)
    row["last_alerted_streak"] = int(streak)
    row["alerted_utc"] = datetime.now(timezone.utc).isoformat()
    state[kind] = row
    try:
        path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _append(row: dict[str, Any], root: Path | None = None) -> None:
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def checklist_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "DESK_CHECKLIST.jsonl"


def write_tick_checklist(out: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Flat pass/fail checks for one desk tick — easy to audit when seats are wrong."""
    root = ensure_data_layout(root)
    steps = {str(s.get("step")): s for s in (out.get("steps") or []) if isinstance(s, dict)}
    inst_rows = [
        r
        for r in (out.get("instances") or [])
        if isinstance(r, dict)
    ]
    tape = out.get("tape_scoreboard") if isinstance(out.get("tape_scoreboard"), dict) else {}
    gates = ((out.get("guard") or {}).get("preflight") or {}) if isinstance(out.get("guard"), dict) else {}
    checks: list[dict[str, Any]] = [
        {
            "id": "single_flight",
            "ok": not bool(out.get("skipped") and out.get("reason") == "single_flight_busy"),
            "detail": out.get("reason"),
        },
        {
            "id": "preflight",
            "ok": bool(gates.get("ok")) or bool(out.get("survival_only")),
            "detail": gates.get("blockers") or steps.get("preflight", {}).get("blockers"),
        },
        {
            "id": "want_record",
            "ok": True,
            "detail": {"want_record": out.get("want_record"), "survival_only": out.get("survival_only")},
        },
        {
            "id": "tape_gap_zero",
            "ok": (not out.get("want_record"))
            or int(tape.get("gap") or 0) == 0
            or bool(out.get("survival_only")),
            "detail": {
                "gap": tape.get("gap"),
                "live": tape.get("live_sessions"),
                "expected": tape.get("expected_sessions"),
                "schedule_unmet": tape.get("schedule_unmet"),
            },
        },
        {
            "id": "schedule_met",
            "ok": (not out.get("want_record"))
            or int(tape.get("schedule_unmet") or 0) == 0
            or bool(out.get("survival_only")),
            "detail": {"schedule_unmet": tape.get("schedule_unmet"), "instances": tape.get("instances")},
        },
    ]
    for row in inst_rows:
        iid = str(row.get("instance_id") or row.get("id") or "")
        action = str(row.get("action") or "")
        on_correct = row.get("on_correct")
        started_ok = row.get("started_ok")
        ok_seat = bool(row.get("ok")) and action not in {
            "failed",
            "retune_to_schedule_failed",
            "skipped",
        }
        if action in {"hold", "retuned", "retuned_to_schedule", "recovered", "tape_started"}:
            ok_seat = True
        if on_correct is False or started_ok is False:
            ok_seat = False
        checks.append(
            {
                "id": f"seat:{iid}",
                "ok": ok_seat,
                "detail": {
                    "action": action,
                    "want": row.get("want") or row.get("channel_id"),
                    "reason": row.get("reason"),
                    "on_correct": on_correct,
                    "status": row.get("status"),
                },
            }
        )
    failed = [c for c in checks if not c.get("ok")]
    row = {
        "utc": _now(),
        "ok": len(failed) == 0,
        "fail_n": len(failed),
        "fails": [c.get("id") for c in failed],
        "checks": checks,
        "want_record": out.get("want_record"),
        "survival_only": out.get("survival_only"),
        "skipped": out.get("skipped"),
        "reason": out.get("reason"),
    }
    path = checklist_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")
    # Human one-pager
    md = root / "indexes" / "DESK_CHECKLIST.md"
    lines = [
        "# Desk checklist",
        "",
        f"Checked `{row['utc']}` · **{'PASS' if row['ok'] else 'FAIL'}** · fails={row['fail_n']}",
        "",
        "| Check | OK | Detail |",
        "|---|---|---|",
    ]
    for c in checks:
        detail = c.get("detail")
        if isinstance(detail, (dict, list)):
            detail_s = json.dumps(detail, default=str)[:120]
        else:
            detail_s = str(detail or "")[:120]
        lines.append(
            f"| `{c.get('id')}` | {'✅' if c.get('ok') else '❌'} | {detail_s} |"
        )
    lines.append("")
    md.write_text("\n".join(lines), encoding="utf-8")
    out["checklist"] = {"ok": row["ok"], "fail_n": row["fail_n"], "fails": row["fails"]}
    return row


def desk_lock_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "farm" / "desk_tick.lock"


def _pid_alive(pid: int) -> bool | None:
    """True=alive, False=dead, None=unknown.

    Prefer psutil. Never treat a vanished PID as alive — that left ghost
    desk_tick.lock holders blocking every tick after a crashed Start-Process.
    """
    if pid <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        pass
    try:
        import ctypes

        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, 0, int(pid))
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        err = ctypes.windll.kernel32.GetLastError()
        # 5 ACCESS_DENIED → likely alive; 87 INVALID_PARAMETER → gone.
        if err == 5:
            return True
        if err in {87, 0}:
            return False
        return None
    except Exception:
        return None


def _cmdline_is_desk_tick(cmdline: list[str] | str | None) -> bool:
    """True for a heavy desk tick only (``desk tick`` / orchestrator main).

    Light commands (``desk preflight`` / ``board`` / ``install-task``) do not count —
    shell double-spawns must not block each other on diagnostics.
    """
    if not cmdline:
        return False
    parts = [str(x) for x in cmdline] if isinstance(cmdline, (list, tuple)) else str(cmdline).split()
    low_parts = [p.lower() for p in parts]
    if "-c" in low_parts:
        return False
    for i, p in enumerate(low_parts):
        if p in {"tools.windows_lab.desk_orchestrator", "desk_orchestrator"} or p.endswith(
            "desk_orchestrator.py"
        ):
            # Module entry defaults to argparse; treat as tick unless a light subcommand
            light = {"preflight", "board", "install-task"}
            return not any(x in light for x in low_parts[i + 1 :])
        if p == "tools.windows_lab" and i + 1 < len(low_parts) and low_parts[i + 1] == "desk":
            sub = low_parts[i + 2] if i + 2 < len(low_parts) else "tick"
            return sub == "tick"
    return False


def _other_desk_pythons() -> tuple[int, list[int]]:
    """Other python PIDs that look like a desk tick (excludes this process)."""
    me = os.getpid()
    pids: list[int] = []
    try:
        import psutil

        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid in {0, me}:
                    continue
                name = (info.get("name") or "").lower()
                if name not in {"python.exe", "pythonw.exe", "python", "pythonw"}:
                    continue
                if _cmdline_is_desk_tick(info.get("cmdline")):
                    pids.append(pid)
            except (psutil.Error, TypeError, ValueError):
                continue
    except Exception:
        return 0, []
    return len(pids), pids


def kill_other_desk_ticks(
    *, keep_pid: int | None = None, why: str = "single_flight"
) -> dict[str, Any]:
    """Force-kill every desk-tick python except ``keep_pid`` (default: this process).

    File lock alone is not enough after reboot: Task Scheduler + manual/agent
    ticks can overlap; the second then blocks preflight or steals ADB leases
    (``lease_held`` / ``dump_sick_hold``) while seats sit in guide.
    """
    keep = int(keep_pid or os.getpid())
    killed: list[dict[str, Any]] = []
    try:
        import psutil

        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid in {0, keep}:
                    continue
                name = (info.get("name") or "").lower()
                if name not in {"python.exe", "pythonw.exe", "python", "pythonw"}:
                    continue
                if not _cmdline_is_desk_tick(info.get("cmdline")):
                    continue
                try:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/F", "/T"],
                            capture_output=True,
                            text=True,
                            timeout=15,
                        )
                    else:
                        os.kill(pid, 9)
                    killed.append({"pid": pid, "ok": True, "why": why})
                except Exception as exc:  # noqa: BLE001
                    killed.append({"pid": pid, "ok": False, "error": str(exc)})
            except (psutil.Error, TypeError, ValueError):
                continue
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "killed": killed, "killed_n": 0}
    return {
        "ok": True,
        "killed": killed,
        "killed_n": sum(1 for k in killed if k.get("ok")),
        "keep_pid": keep,
        "why": why,
    }


def _hd_player_count() -> int:
    try:
        raw = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-Process HD-Player -ErrorAction SilentlyContinue | Measure-Object).Count",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return int((raw.stdout or "0").strip() or 0)
    except Exception:
        return 0


def acquire_desk_lock(root: Path | None = None) -> tuple[bool, dict[str, Any]]:
    """Single-flight: only one desk tick may run.

    Reclaim **only when the holder PID is dead** (or lock is ancient with no
    pid). Never kill/reclaim a live desk mid-retune — that emptied streamer
    locks and darked both seats.
    """
    path = desk_lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    row = {
        "pid": os.getpid(),
        "started_unix": now,
        "started_utc": _now(),
        "heartbeat_unix": now,
        "hostname": os.environ.get("COMPUTERNAME"),
    }

    def _try_create() -> bool:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps(row, indent=2).encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            return False

    if _try_create():
        return True, row

    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        cur = {}
    pid = int(cur.get("pid") or 0)
    started = float(cur.get("started_unix") or 0)
    hb = float(cur.get("heartbeat_unix") or started or 0)
    age = now - started if started else 99999
    hb_age = now - hb if hb else 99999
    if pid == os.getpid():
        return True, cur
    alive = _pid_alive(pid) if pid else False
    hung_alive = bool(alive is True and hb_age >= HB_HUNG_SEC)
    # Live holder with fresh-enough heartbeat → yield.
    if alive is True and not hung_alive:
        return False, {
            "error": "desk_tick_already_running",
            "holder": cur,
            "age_sec": round(age, 1),
            "heartbeat_age_sec": round(hb_age, 1),
            "heartbeat_stale": hb_age >= HB_STALE_SEC,
        }
    # Dead PID, hung-alive (no HB for HB_HUNG_SEC), or ancient empty lock.
    if alive is not False and pid and not hung_alive:
        # Indeterminate liveness — do not steal.
        return False, {
            "error": "desk_tick_holder_liveness_unknown",
            "holder": cur,
            "age_sec": round(age, 1),
        }
    if not pid and age < LOCK_STALE_SEC:
        return False, {
            "error": "desk_tick_already_running",
            "holder": cur,
            "age_sec": round(age, 1),
        }
    if hung_alive and pid and pid != os.getpid():
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F", "/T"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            else:
                os.kill(pid, 9)
        except Exception:
            pass
    try:
        path.unlink(missing_ok=True)
    except Exception:
        return False, {"error": "desk_lock_reclaim_failed", "holder": cur}
    row["reclaimed_utc"] = _now()
    row["reclaimed_from_pid"] = pid or None
    row["reclaim_why"] = (
        "holder_hung_heartbeat"
        if hung_alive
        else ("holder_dead" if alive is False else "ancient_lock")
    )
    if _try_create():
        return True, row
    return False, {
        "error": "desk_tick_race_lost",
        "holder_hint": cur,
    }


def heartbeat_desk_lock(root: Path | None = None) -> None:
    path = desk_lock_path(root)
    if not path.is_file():
        return
    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if int(cur.get("pid") or 0) != os.getpid():
        return
    cur["heartbeat_unix"] = time.time()
    cur["heartbeat_utc"] = _now()
    path.write_text(json.dumps(cur, indent=2), encoding="utf-8")


class _DeskHeartbeat:
    """Background heartbeat so a long ADB/open cannot look hung and get killed."""

    def __init__(self, root: Path, *, interval_s: float = 20.0) -> None:
        self._root = root
        self._interval = max(5.0, float(interval_s))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        heartbeat_desk_lock(self._root)

        def _loop() -> None:
            while not self._stop.wait(self._interval):
                try:
                    heartbeat_desk_lock(self._root)
                except Exception:
                    pass

        self._thread = threading.Thread(
            target=_loop, name="desk-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=2.0)


def release_desk_lock(root: Path | None = None) -> None:
    path = desk_lock_path(root)
    if not path.is_file():
        return
    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
        if int(cur.get("pid") or 0) not in {0, os.getpid()}:
            return  # someone else owns it
    except Exception:
        pass
    path.unlink(missing_ok=True)


def preflight(
    root: Path | None = None,
    *,
    hold_lock: bool = False,
) -> dict[str, Any]:
    """Resource + overlap gates before any heavy subroutine.

    When ``hold_lock`` is True we already won single-flight; other desk PIDs are
    a warning (racer exiting), not a hard block — the lock file is authoritative.
    """
    mem = memory_snapshot()
    hd = _hd_player_count()
    other_n, other_pids = _other_desk_pythons()
    blockers: list[str] = []
    warnings: list[str] = []

    avail = float(mem.get("avail_gb") or 0)
    disk = float(mem.get("disk_free_gb") or 0)
    if avail and avail < MIN_RAM_GB:
        blockers.append(f"ram_free_gb={avail}<{MIN_RAM_GB}")
    if disk and disk < MIN_DISK_GB:
        blockers.append(f"disk_free_gb={disk}<{MIN_DISK_GB}")
    if hd > MAX_HD_PLAYERS:
        blockers.append(f"hd_players={hd}>{MAX_HD_PLAYERS}")
    if other_n > 0:
        msg = f"other_desk_pythons={other_n}:{other_pids}"
        if hold_lock:
            warnings.append(msg)
        else:
            blockers.append(msg)
    if mem.get("load_pct") is not None and int(mem["load_pct"]) >= 92:
        warnings.append(f"memory_load_pct={mem['load_pct']}")
    if avail and avail < MIN_RAM_GB + 2:
        warnings.append("ram_near_floor")

    allow_record = not blockers and bool(mem.get("allow_record", True))
    # Stuck menus must still be fixed under RAM pressure — parking a clone and
    # BACK-out recover free memory; skipping them leaves search_ui forever.
    ram_only = bool(blockers) and all(str(b).startswith("ram_free_gb=") for b in blockers)
    allow_recover = (not blockers) or ram_only
    # Vision only when the host can host Ollama without thrashing. A prior
    # "named locks always get moondream" override (floor 0 GB) caused a death
    # spiral: RAM abort → still load llama-server → crash/respawn → resident
    # 10+ GB → free stays under MIN_RAM → retune never runs. Heuristic snap
    # under pressure; vision returns once free clears the floor.
    min_vision_gb = float(
        os.environ.get("OHUSH_DESK_MIN_RAM_VISION_GB") or 6.0
    )
    allow_vision = (not blockers) and avail is not None and avail >= min_vision_gb
    named_lock = False
    try:
        from .locks import get_lock
        from .instances import list_instances

        for row in list_instances(root) or []:
            iid = str((row or {}).get("id") or "")
            if not iid:
                continue
            lk = get_lock("streamers", iid, root=root)
            if not lk:
                continue
            sid = str(lk.get("session_id") or "")
            if lk.get("job_id") and "ON_AIR" not in sid.upper():
                named_lock = True
                break
    except Exception:
        named_lock = False
    if ram_only and named_lock:
        warnings.append(
            f"vision_skipped_ram_pressure avail={avail:.2f}<{min_vision_gb}"
            if avail is not None
            else "vision_skipped_ram_pressure"
        )
    # Survival: heartbeat / park excess even when record is blocked by RAM.
    allow_survival = allow_recover

    return {
        "ok": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "memory": mem,
        "hd_players": hd,
        "other_desk_pythons": other_n,
        "other_desk_pids": other_pids,
        "allow_record": allow_record,
        "allow_recover": allow_recover,
        "allow_vision": allow_vision,
        "named_capture_lock": named_lock,
        "allow_survival": allow_survival,
        "limits": {
            "max_streams": _desk_max_streams(),
            # Display floor; tick() raises recover_budget above this for fleet size.
            "max_recoveries": MAX_RECOVERIES_PER_TICK,
            "max_vision": MAX_VISION_PER_TICK,
            "max_hd_players": MAX_HD_PLAYERS,
            "min_ram_gb": MIN_RAM_GB,
            "min_disk_gb": MIN_DISK_GB,
            "lock_stale_sec": LOCK_STALE_SEC,
        },
    }


def _run_module(args: list[str], *, timeout: float = 600.0) -> dict[str, Any]:
    py = str(_python())
    repo = str(_repo_root())
    try:
        proc = subprocess.run(
            [py, "-m", "tools.windows_lab", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "OHUSH_DATA_ROOT": str(ensure_data_layout())},
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        parsed = None
        if out.startswith("{") or out.startswith("["):
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError:
                # last JSON object in output
                idx = out.rfind("\n{")
                if idx >= 0:
                    try:
                        parsed = json.loads(out[idx + 1 :])
                    except json.JSONDecodeError:
                        parsed = None
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "parsed": parsed,
            "stdout_tail": out[-1500:],
            "stderr_tail": err[-800:],
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def enabled_streamers(root: Path | None = None) -> list[dict[str, Any]]:
    rows = []
    for r in list_instances(root):
        if not r.get("enabled", True):
            continue
        if str(r.get("source_kind") or "streamers") != "streamers":
            continue
        rows.append(r)
    # Prefer player fleet (BlueStacks Nougat engines). Tiramisu last — login/ADB flaky.
    def _rank(row: dict[str, Any]) -> tuple[int, int, str]:
        iid = str(row.get("id") or "")
        if row.get("player") is not None:
            return (0, int(row["player"]), iid)
        if iid == "Tiramisu64":
            return (90, 0, iid)
        return (50, 0, iid)

    rows.sort(key=_rank)
    return rows


def decisions_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "desk_decisions.jsonl"


def log_decision(
    decision: str,
    *,
    instance_id: str | None = None,
    ok: bool | None = None,
    detail: str = "",
    extra: dict[str, Any] | None = None,
    root: Path | None = None,
) -> None:
    """Append a human-grepable desk decision (why ESPN stayed / why FOX opened)."""
    root = ensure_data_layout(root)
    row = {
        "utc": datetime.now(timezone.utc).isoformat(),
        "decision": decision,
        "instance_id": instance_id,
        "ok": ok,
        "detail": detail,
        **(extra or {}),
    }
    # Stamp lock/job intent so postmortems show "had MNF_ESPN but opened WAGA".
    if instance_id and "lock" not in row:
        try:
            from .locks import get_lock
            from .recovery_target import resolve_recovery_target

            lock = get_lock("streamers", instance_id, root=root)
            tgt = resolve_recovery_target(instance_id, root=root)
            row["lock_session"] = (lock or {}).get("session_id")
            row["lock_job_id"] = (lock or {}).get("job_id")
            row["intended"] = {
                k: tgt.get(k)
                for k in ("kind", "channel_id", "shortcut_id", "nav_route", "label", "why")
            }
        except Exception as exc:  # noqa: BLE001
            row["intent_error"] = str(exc)
    path = decisions_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")
    _emit_desk_receipt(
        decision,
        instance_id=instance_id,
        ok=ok,
        detail=detail,
        extra=extra,
        root=root,
    )


def _emit_desk_receipt(
    step: str,
    *,
    instance_id: str | None = None,
    ok: bool | None = None,
    detail: str = "",
    extra: dict[str, Any] | None = None,
    root: Path | None = None,
) -> None:
    """Atomic farm_run receipt for every desk control decision."""
    try:
        from .farm_ops import emit

        emit(
            f"desk_{step}",
            detail=detail or step,
            instance_id=instance_id,
            ok=ok,
            extra={"desk_step": step, **(extra or {})},
            root=root,
        )
    except Exception:
        pass


def restart_frozen_take(
    instance_id: str,
    *,
    root: Path | None = None,
    minutes: float = DEFAULT_MINUTES,
    channel_id: str = "ON_AIR_CONTINUE",
    why: str = "picture_frozen",
    want_record: bool = True,
) -> dict[str, Any]:
    """Unstick a frozen player, then start tape on the scheduled channel.

    Order:
      0. Storm/cooldown gate — refuse if recover cap hit
      1a. Schedule retune: soft-unlock only (keep capture PIDs) → open → stop
           only after open_ok; open fail restores the prior lock (no dark gap)
      1b. Freeze recover: stop + release first (ADB recover needs unlocked box)
      2. Force picture recover (hard after 2nd; skipped on clean schedule)
      3. Open scheduled shortcut when we have a real channel id
      4. Confirm pixels moving AND not off-air slate
      5. Start on-air record only if proof passed
    """
    root = ensure_data_layout(root)
    steps: list[dict[str, Any]] = []
    # Normalize board-contract why so cooldown bypass + no-storm always apply.
    raw_why = str(why or "picture_frozen")
    if raw_why in {"schedule_open", "schedule_retune"} or raw_why.startswith("schedule_"):
        schedule_contract = True
        why = raw_why if raw_why.startswith("schedule_") else f"schedule_{raw_why}"
    else:
        schedule_contract = False
        why = raw_why

    lease_owner = f"restart_frozen_take:{os.getpid()}"
    lease: dict[str, Any] = {"ok": True, "skipped": True}
    cid_u = str(channel_id or "").upper()
    local_flagship = bool(cid_u) and (
        cid_u.endswith("_LOCAL_FLAGSHIP") or "LOCAL_FLAGSHIP" in cid_u
    )
    # Dump sick: hold prior tape — never guide-search / channel_open blind.
    try:
        from .ui_dump import guide_blocked_by_dump

        dump_gate = guide_blocked_by_dump(instance_id, root=root)
        if dump_gate.get("blocked"):
            steps.append(
                {
                    "step": "dump_sick_hold",
                    "ok": True,
                    "why": dump_gate.get("why"),
                    "circuit": dump_gate.get("circuit"),
                    "streak": dump_gate.get("streak"),
                    "local_flagship": local_flagship,
                }
            )
            try:
                from .desk_freeze import arm_schedule_open_cooldown

                arm_schedule_open_cooldown(instance_id, root=root, seconds=90.0)
            except Exception:
                pass
            return {
                "ok": False,
                "skipped": True,
                "why": why,
                "reason": "dump_sick_hold",
                "dump_gate": dump_gate,
                "steps": steps,
                "channel_id": channel_id,
            }
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "dump_sick_check", "ok": False, "error": str(exc)})
    try:
        from .pipeline_lease import acquire_lease, release_lease

        lease = acquire_lease(
            instance_id,
            owner=lease_owner,
            purpose=why,
            root=root,
        )
        if not lease.get("ok"):
            steps.append({"step": "pipeline_lease", **lease})
            return {
                "ok": False,
                "skipped": True,
                "why": why,
                "reason": "lease_held",
                "lease": lease,
                "steps": steps,
                "channel_id": channel_id,
            }
        steps.append({"step": "pipeline_lease", "ok": True, "purpose": why})
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "pipeline_lease", "ok": True, "error": str(exc)})

    try:
        from .desk_freeze import recover_allowed

        gate = recover_allowed(instance_id, root=root)
        # Schedule may bypass storm / motion-proof cooldowns from picture
        # recover. Failed schedule opens arm schedule_open_cooldown — honor it.
        gate_why = str(gate.get("why") or "")
        bypass_ok = bool(
            schedule_contract
            and not gate.get("allowed")
            and not gate_why.startswith("schedule_open_cooldown")
            and (
                gate_why.startswith("storm_hold")
                or gate_why.startswith("awaiting_motion_proof")
                or gate_why.startswith("recover_cooldown")
            )
        )
        if not gate.get("allowed") and not bypass_ok:
            steps.append({"step": "recover_gate", "ok": False, "reason": gate.get("why")})
            try:
                from .pipeline_lease import release_lease

                release_lease(instance_id, root=root, owner=lease_owner)
            except Exception:
                pass
            return {
                "ok": False,
                "skipped": True,
                "why": why,
                "reason": gate.get("why"),
                "gate": gate,
                "steps": steps,
                "channel_id": channel_id,
            }
        if gate.get("storm_yield"):
            try:
                from .desk_freeze import mark_storm_yield_used

                mark_storm_yield_used(instance_id, root=root)
            except Exception:
                pass
        steps.append(
            {
                "step": "recover_gate",
                "ok": True,
                "recover_count": gate.get("recover_count"),
                "bypassed": bypass_ok,
                "storm_yield": bool(gate.get("storm_yield")),
                "gate_why": gate.get("why"),
            }
        )
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "recover_gate", "ok": True, "error": str(exc)})

    lock = get_lock("streamers", instance_id, root)
    session_id_before = str((lock or {}).get("session_id") or "")
    holder = (lock or {}).get("holder_pid")
    job_id_before = (lock or {}).get("job_id")
    soft_unlock = False
    stopped: dict[str, Any] = {"ok": True, "skipped": True, "reason": "no_lock"}
    if schedule_contract and lock:
        # Soft-unlock only — capture PIDs keep writing until open proves.
        try:
            from .locks import release

            release("streamers", instance_id, root=root)
            soft_unlock = True
            stopped = {
                "ok": True,
                "skipped": True,
                "reason": "deferred_until_open_ok",
                "session_id": session_id_before or None,
            }
            steps.append(
                {
                    "step": "soft_unlock_for_open",
                    "ok": True,
                    "session_id": session_id_before or None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            steps.append(
                {"step": "soft_unlock_for_open", "ok": False, "error": str(exc)}
            )
            stopped = {"ok": False, "error": str(exc)}
    elif lock:
        # Freeze path: stop-first so picture recover can touch the box.
        try:
            from .farm_ops import stop_job_capture

            stopped = stop_job_capture(
                {
                    "session_id": session_id_before,
                    "instance_id": instance_id,
                    # Never pass holder for starting_ — stop_job_capture finds child.
                    "pid": None
                    if session_id_before.startswith("starting_")
                    else holder,
                },
                root=root,
                reason=f"restart_frozen_take:{why}",
            )
        except Exception as exc:  # noqa: BLE001
            stopped = {"ok": False, "error": str(exc)}
            try:
                from .locks import release

                release("streamers", instance_id, root=root)
            except Exception:
                pass
        steps.append(
            {
                "step": "stop_capture",
                **{k: stopped.get(k) for k in ("ok", "killed_pids", "error", "reason")},
            }
        )
        # Ensure lock is gone before open — live_capture_lock makes nav/open no-op.
        try:
            from .locks import get_lock as _gl, release as _rel

            still = _gl("streamers", instance_id, root)
            if still:
                _rel("streamers", instance_id, root=root)
                steps.append(
                    {
                        "step": "force_release_before_open",
                        "ok": True,
                        "was": still.get("session_id"),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            steps.append(
                {"step": "force_release_before_open", "ok": False, "error": str(exc)}
            )
    else:
        steps.append(
            {
                "step": "stop_capture",
                **{k: stopped.get(k) for k in ("ok", "killed_pids", "error", "reason")},
            }
        )

    # Schedule opens must NOT feed storm brake. Freeze recovers still bump.
    # Failed schedule opens still get a short cooldown via bump_recover=False
    # + note_schedule_attempt below after proof.
    try:
        from .desk_freeze import clear_freeze_baseline

        clear_freeze_baseline(
            instance_id, root=root, bump_recover=not schedule_contract
        )
    except Exception:
        pass

    recovered: dict[str, Any] = {"ok": False, "skipped": True}
    escalate = 0
    try:
        from .desk_freeze import instance_freeze_stuck

        escalate = int((instance_freeze_stuck(instance_id, root=root) or {}).get("recover_count") or 0)
    except Exception:
        escalate = 0
    # Board retune: skip picture thrash unless proven broken / escalate.
    skip_recover = schedule_contract and escalate < 2 and not str(why).startswith("escalate:")
    if skip_recover:
        recovered = {"ok": True, "skipped": True, "reason": "schedule_skip_picture_recover"}
        steps.append(
            {
                "step": "force_picture_recover",
                "ok": True,
                "skipped": True,
                "reason": "schedule_skip_picture_recover",
                "escalate": escalate,
            }
        )
    else:
        try:
            from .heartbeat_fix import fix_instance_if_failing

            # 2nd+ recover in window: hard Streamers recover loop.
            if escalate >= 2 or str(why).startswith("escalate:"):
                try:
                    from .streamers_recover import recover_loop

                    recovered = recover_loop(
                        instance_id, root=root, goal="picture", max_steps=8
                    )
                except Exception:
                    recovered = fix_instance_if_failing(instance_id, root=root, force=True)
            else:
                recovered = fix_instance_if_failing(instance_id, root=root, force=True)
        except Exception as exc:  # noqa: BLE001
            recovered = {"ok": False, "error": str(exc)}
        steps.append(
            {
                "step": "force_picture_recover",
                "ok": bool(recovered.get("ok")),
                "skipped": recovered.get("skipped"),
                "reason": recovered.get("reason") or recovered.get("error"),
                "escalate": escalate,
            }
        )

    opened: dict[str, Any] | None = None
    cid = str(channel_id or "").strip()
    if cid and cid.upper() not in {"ON_AIR_CONTINUE", "ON_AIR", ""}:
        open_timeout_s = float(os.environ.get("OHUSH_OPEN_TIMEOUT_S") or 120)

        def _renew_pipeline_lease() -> None:
            try:
                from .pipeline_lease import renew_lease

                renew_lease(
                    instance_id,
                    root=root,
                    owner=lease_owner,
                    purpose=why,
                    ttl_s=max(180.0, open_timeout_s + 60.0),
                )
            except Exception:
                pass

        def _open_bounded(fn, *a, **k):
            """Hard-bound open: return on timeout without waiting on the thread.

            ``with ThreadPoolExecutor`` calls shutdown(wait=True) on exit, which
            re-hangs the desk on a stuck ADB open. Keep a daemon pool instead.
            """
            import concurrent.futures

            _renew_pipeline_lease()
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            fut = pool.submit(fn, *a, **k)
            try:
                return fut.result(timeout=open_timeout_s)
            except concurrent.futures.TimeoutError:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    pool.shutdown(wait=False)
                except Exception:
                    pass
                return {
                    "ok": False,
                    "error": f"open_timeout:{int(open_timeout_s)}s",
                }
            except Exception as exc:  # noqa: BLE001
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                return {"ok": False, "error": f"open:{exc}"}
            else:
                _renew_pipeline_lease()
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    pool.shutdown(wait=False)
                except Exception:
                    pass

        # Locals/flagships: skip open_shortcut — it hung on missing synthetic
        # ids before market fallback ever ran (KABC miss starved NY/Chicago).
        cid_u = cid.upper()
        try:
            from .touch_channel import load_assignment_for_instance
            from .us_locals import open_local, open_local_for_shortcut
            from .streamers_open import open_shortcut

            asg = load_assignment_for_instance(instance_id, root=root) or {}
            local = asg.get("local") if isinstance(asg.get("local"), dict) else {}
            is_local_cid = (
                "LOCAL" in cid_u
                or cid_u.endswith("_FLAGSHIP")
                or bool(local)
                or bool(asg.get("any_us_local"))
            )
            if is_local_cid:
                shortcut_id = str(
                    asg.get("shortcut_id") or local.get("shortcut_id") or cid
                )
                preferred = list(asg.get("preferred_markets") or [])
                if local.get("market"):
                    preferred = [str(local["market"])] + [
                        m for m in preferred if m != local.get("market")
                    ]
                opened = _open_bounded(
                    open_local_for_shortcut,
                    shortcut_id,
                    instance_id=instance_id,
                    root=root,
                    preferred_markets=preferred,
                )
                if not (opened or {}).get("ok"):
                    net = str(local.get("network") or "")
                    if not net:
                        for n in ("ABC", "CBS", "NBC", "FOX"):
                            if n in cid_u:
                                net = n
                                break
                    if net:
                        opened = _open_bounded(
                            open_local,
                            net,
                            market=None,
                            instance_id=instance_id,
                            root=root,
                        )
            else:
                opened = _open_bounded(
                    open_shortcut, cid, instance_id=instance_id, root=root
                )
        except Exception as exc:  # noqa: BLE001
            opened = {"ok": False, "error": f"open:{exc}"}
        steps.append(
            {
                "step": "open_scheduled_channel",
                "ok": bool((opened or {}).get("ok")),
                "channel_id": cid,
                "error": (opened or {}).get("error"),
            }
        )

    motion: dict[str, Any] = {"ok": False}
    try:
        import time as _time

        from .desk_freeze import capture_freeze_frame, compare_to_prev, clear_freeze_baseline

        # Re-baseline frame only — do not bump recover_count again.
        clear_freeze_baseline(instance_id, root=root, bump_recover=False)
        shot1 = capture_freeze_frame(instance_id, root=root)
        if shot1.get("ok"):
            compare_to_prev(instance_id, Path(str(shot1["path"])), root=root)
            _time.sleep(2.0)
            shot2 = capture_freeze_frame(instance_id, root=root)
            if shot2.get("ok"):
                motion = compare_to_prev(
                    instance_id, Path(str(shot2["path"])), root=root
                )
    except Exception as exc:  # noqa: BLE001
        motion = {"ok": False, "error": str(exc)}
    picture_moving = bool(motion.get("ok")) and not bool(motion.get("frozen_now")) and not bool(
        motion.get("needs_recover")
    )
    if motion.get("baseline"):
        picture_moving = True

    # Refuse start on off-air / near-black slate even if pixels twitch.
    off_air: dict[str, Any] = {"off_air": False}
    try:
        from .off_air_gate import classify_off_air

        frame_path = motion.get("frame") or (motion.get("score") or {}).get("path")
        # Fall back to latest freeze frame path.
        if not frame_path:
            from .desk_freeze import _frame_path

            fp = _frame_path(root, instance_id)
            if fp.is_file():
                frame_path = str(fp)
        off_air = classify_off_air(texts=[], frame_path=frame_path)
    except Exception as exc:  # noqa: BLE001
        off_air = {"off_air": False, "error": str(exc)}
    slate_ok = not bool(off_air.get("off_air"))
    # Identity may stand in for the *open receipt* only — never override
    # motion/slate. Require fresh player_* chrome (not guide/search).
    identity_match = False
    ident_ui = ""
    if not (opened or {}).get("ok") and cid:
        try:
            from .recording_schedule import _want_local_network
            from .touch_channel import load_assignment_for_instance

            asg_local = load_assignment_for_instance(instance_id, root=root) or {}
            want_net = _want_local_network(asg_local or {"channel_id": cid})
            ident = identity_on_air_health(
                instance_id, root=root, session_id=None, save_shot=False
            )
            idn = (ident or {}).get("identity") or {}
            ident_ui = str(
                ((ident or {}).get("probe") or {}).get("ui_kind")
                or idn.get("ui_kind")
                or ""
            ).lower()
            got_net = str(idn.get("network") or "").upper()
            got_calls = str(idn.get("calls") or "").upper()
            player_chrome = ident_ui.startswith("player")
            flagship_want = (
                cid.upper().endswith("_LOCAL_FLAGSHIP")
                or "LOCAL_FLAGSHIP" in cid.upper()
            )
            any_local_ok = bool(
                asg_local.get("any_us_local") or "LOCAL" in cid.upper()
            )
            # LOCAL_FLAGSHIP must be a big-DMA call (WABC/KABC/…) — WEHT Evansville
            # matching "ABC" used to count as open success and thrash the seat.
            flagship_ok = True
            if flagship_want:
                try:
                    from .us_locals import is_flagship_calls

                    flagship_ok = bool(is_flagship_calls(want_net, got_calls))
                except Exception:
                    flagship_ok = bool(got_calls)
            if (
                player_chrome
                and want_net
                and got_net == want_net
                and any_local_ok
                and flagship_ok
            ):
                identity_match = True
                opened = {
                    **(opened or {}),
                    "ok": True,
                    "via": "identity_already_on_network",
                    "network": got_net,
                    "calls": got_calls or None,
                    "ui_kind": ident_ui,
                    "selected_title": idn.get("selected_title"),
                }
            else:
                # Nationals (CNN / FOX NEWS / ESPN): glass chrome must name them.
                try:
                    from .recording_schedule import live_identity_matches_channel

                    glass = live_identity_matches_channel(
                        {
                            "ui_kind": ident_ui,
                            "selected_title": idn.get("selected_title"),
                            "program_title": idn.get("program_title")
                            or idn.get("program_key"),
                            "local_network": got_net,
                            "local_calls": got_calls,
                            "network": got_net,
                            "calls": got_calls,
                            "channel_id": idn.get("channel_id"),
                        },
                        cid,
                    )
                    if player_chrome and glass.get("ok"):
                        identity_match = True
                        opened = {
                            **(opened or {}),
                            "ok": True,
                            "via": "identity_glass_match",
                            "network": got_net or None,
                            "calls": got_calls or None,
                            "ui_kind": ident_ui,
                            "selected_title": idn.get("selected_title"),
                            "match_why": glass.get("why"),
                        }
                except Exception:
                    pass
            if (
                player_chrome
                and want_net
                and got_net == want_net
                and any_local_ok
                and flagship_want
                and not flagship_ok
            ):
                steps.append(
                    {
                        "step": "refuse_non_flagship_identity",
                        "ok": False,
                        "want": cid,
                        "network": got_net,
                        "calls": got_calls or None,
                        "why": "flagship_requires_big_dma",
                    }
                )
        except Exception:
            identity_match = False

    # opened is None when we did not attempt an open (ON_AIR path).
    # A present dict without ok=True is a failed open — never default True.
    if opened is None:
        open_ok = True
    else:
        open_ok = bool(opened.get("ok") is True) or identity_match

    # Open claimed ok but landed a small-market ABC (etc.) — refuse for FLAGSHIP.
    if open_ok and cid and (
        cid.upper().endswith("_LOCAL_FLAGSHIP") or "LOCAL_FLAGSHIP" in cid.upper()
    ):
        try:
            from .us_locals import is_flagship_calls
            from .recording_schedule import _want_local_network

            pick = (opened or {}).get("pick") if isinstance(opened, dict) else None
            pick = pick if isinstance(pick, dict) else {}
            net = str(
                pick.get("network")
                or (opened or {}).get("network")
                or _want_local_network({"channel_id": cid})
                or ""
            )
            calls = str(
                pick.get("calls")
                or (opened or {}).get("calls")
                or ""
            )
            if calls and not is_flagship_calls(net, calls):
                open_ok = False
                identity_match = False
                if isinstance(opened, dict):
                    opened = {
                        **opened,
                        "ok": False,
                        "error": f"non_flagship_dma:{calls}",
                    }
                steps.append(
                    {
                        "step": "refuse_non_flagship_open",
                        "ok": False,
                        "calls": calls,
                        "network": net,
                        "want": cid,
                    }
                )
        except Exception:
            pass

    # Schedule soft-unlock: open fail → restore prior lock (never dark).
    # Open ok → stop the prior take now, then continue into proof/start.
    if schedule_contract and soft_unlock and session_id_before:
        if not open_ok:
            restored = False
            try:
                from .locks import acquire as _acq
                from .desk_freeze import arm_schedule_open_cooldown

                ok_acq, _row = _acq(
                    "streamers",
                    instance_id,
                    session_id=session_id_before,
                    job_id=job_id_before,
                    holder_pid=int(holder) if holder else None,
                    root=root,
                )
                restored = bool(ok_acq)
                arm_schedule_open_cooldown(instance_id, root=root, seconds=90.0)
            except Exception as exc:  # noqa: BLE001
                steps.append(
                    {
                        "step": "restore_lock_open_failed",
                        "ok": False,
                        "error": str(exc),
                    }
                )
            else:
                steps.append(
                    {
                        "step": "restore_lock_open_failed",
                        "ok": restored,
                        "session_id": session_id_before,
                    }
                )
            try:
                from .pipeline_lease import release_lease

                release_lease(instance_id, root=root, owner=lease_owner)
            except Exception:
                pass
            # Keep prior tape. Locals hard-stop in seat_agent (no clear+retry).
            return {
                "ok": False,
                "skipped": False,
                "schedule_unmet": True,
                "why": why,
                "reason": "open_failed_keep_prior_tape",
                "stopped": stopped,
                "recovered": recovered,
                "opened": opened,
                "motion": {
                    "picture_moving": picture_moving,
                    "frozen_now": motion.get("frozen_now"),
                    "mean_diff": motion.get("mean_diff"),
                    "slate_ok": slate_ok,
                    "proof_ok": False,
                    "identity_match": identity_match,
                    "unverified_rescue": False,
                },
                "started": None,
                "session_id_before": session_id_before or None,
                "channel_id": cid,
                "steps": steps,
            }
        try:
            from .farm_ops import stop_job_capture

            stopped = stop_job_capture(
                {
                    "session_id": session_id_before,
                    "instance_id": instance_id,
                    "pid": None
                    if session_id_before.startswith("starting_")
                    else holder,
                },
                root=root,
                reason=f"restart_frozen_take:{why}:after_open_ok",
            )
        except Exception as exc:  # noqa: BLE001
            stopped = {"ok": False, "error": str(exc)}
        soft_unlock = False
        steps.append(
            {
                "step": "stop_capture",
                **{k: stopped.get(k) for k in ("ok", "killed_pids", "error", "reason")},
                "after_open_ok": True,
            }
        )

    proof_ok = bool(picture_moving and slate_ok and open_ok)
    # Soft caption-band slate: allow start when motion + open/identity ok.
    if (
        not slate_ok
        and picture_moving
        and open_ok
        and str(off_air.get("why") or "") == "frame_caption_band"
    ):
        proof_ok = True
        slate_ok = True
    # ON_AIR_CONTINUE with motion+not-slate is enough when we didn't open.
    if cid.upper() in {"ON_AIR_CONTINUE", "ON_AIR", ""}:
        proof_ok = bool(picture_moving and slate_ok)

    steps.append(
        {
            "step": "confirm_motion",
            "ok": picture_moving,
            "frozen_now": motion.get("frozen_now"),
            "mean_diff": motion.get("mean_diff"),
            "error": motion.get("error"),
        }
    )
    steps.append(
        {
            "step": "confirm_not_slate",
            "ok": slate_ok,
            "off_air": off_air.get("off_air"),
            "why": off_air.get("why"),
        }
    )
    steps.append(
        {
            "step": "identity_open_receipt",
            "ok": identity_match,
            "ui_kind": ident_ui or None,
        }
    )

    started: dict[str, Any] | None = None
    start_cid = cid or "ON_AIR_CONTINUE"
    unverified_rescue = False
    named_want = str(cid or "").upper() not in {"", "ON_AIR", "ON_AIR_CONTINUE"}
    # Named open failed → never start that channel id (open_receipt will refuse).
    open_failed = opened is not None and opened.get("ok") is not True and not identity_match
    # Fail closed to tape for filler only. Named board want: never paper over
    # with ON_AIR_CONTINUE — seat_agent retries the real channel next minute.
    if want_record and (not proof_ok or open_failed):
        steps.append(
            {
                "step": "proof_failed_keep_tape",
                "picture_moving": picture_moving,
                "slate_ok": slate_ok,
                "opened": bool(opened and opened.get("ok") is True),
                "identity_match": identity_match,
                "open_failed": open_failed,
            }
        )
        if identity_match and named_want:
            start_cid = cid
            proof_ok = True
            unverified_rescue = True
        elif named_want:
            start_cid = cid
            proof_ok = False
            unverified_rescue = False
            steps.append(
                {
                    "step": "named_want_no_continue_filler",
                    "ok": True,
                    "want": cid,
                    "why": "refuse_continue_when_board_named",
                }
            )
        else:
            start_cid = "ON_AIR_CONTINUE"
            proof_ok = True  # filler: start unverified tape rather than silence
            unverified_rescue = True
        # Brake the next schedule_open loop — short cooldown only (no storm).
        try:
            from .desk_freeze import arm_schedule_open_cooldown

            arm_schedule_open_cooldown(instance_id, root=root, seconds=90.0)
        except Exception:
            pass
    # Named session labels only when glass already matches the board want.
    if (
        want_record
        and proof_ok
        and str(start_cid or "").upper() not in {"", "ON_AIR", "ON_AIR_CONTINUE"}
    ):
        try:
            from .recording_schedule import live_identity_matches_channel

            glass_pl = {
                "ui_kind": (opened or {}).get("ui_kind")
                or ident_ui
                or "player_fullscreen",
                "selected_title": (opened or {}).get("selected_title")
                or (opened or {}).get("channel_title")
                or (opened or {}).get("title"),
                "program_title": (opened or {}).get("program_title"),
                "local_network": (opened or {}).get("network"),
                "local_calls": (opened or {}).get("calls"),
                "network": (opened or {}).get("network"),
                "calls": (opened or {}).get("calls"),
            }
            glass = live_identity_matches_channel(glass_pl, start_cid)
            if not glass.get("ok") and not identity_match:
                steps.append(
                    {
                        "step": "named_label_refused_wrong_glass",
                        "ok": False,
                        "wanted": start_cid,
                        "why": glass.get("why"),
                        "blob": (glass.get("blob") or "")[:120],
                    }
                )
                # Named want: refuse CONTINUE. Filler may still rescue.
                if named_want:
                    proof_ok = False
                    unverified_rescue = False
                    steps.append(
                        {
                            "step": "named_want_no_continue_filler",
                            "ok": True,
                            "want": start_cid,
                            "why": "wrong_glass",
                        }
                    )
                else:
                    start_cid = "ON_AIR_CONTINUE"
                    unverified_rescue = True
        except Exception as exc:  # noqa: BLE001
            steps.append(
                {
                    "step": "named_label_glass_check",
                    "ok": False,
                    "error": str(exc),
                }
            )
            if named_want:
                proof_ok = False
                unverified_rescue = False
            else:
                start_cid = "ON_AIR_CONTINUE"
                unverified_rescue = True
    if want_record and proof_ok:
        busy = get_lock("streamers", instance_id, root)
        if busy:
            # Foreign live claim — do not kill; abort start.
            busy_sid = str(busy.get("session_id") or "")
            if busy_sid and not busy_sid.startswith("starting_"):
                steps.append(
                    {
                        "step": "clear_race_lock",
                        "ok": False,
                        "skipped": True,
                        "reason": "foreign_live_claim",
                        "session_id": busy_sid,
                    }
                )
                started = {
                    "ok": False,
                    "error": "foreign_live_claim",
                    "session_id": busy_sid,
                }
            else:
                try:
                    from .farm_ops import stop_job_capture

                    stop_job_capture(
                        {
                            "session_id": busy_sid,
                            "instance_id": instance_id,
                            "pid": None,
                        },
                        root=root,
                        reason="restart_frozen_take:clear_starting_lock",
                    )
                    steps.append({"step": "clear_race_lock", "ok": True})
                except Exception as exc:  # noqa: BLE001
                    steps.append(
                        {"step": "clear_race_lock", "ok": False, "error": str(exc)}
                    )
        if not (started and started.get("error") == "foreign_live_claim"):
            rescue_tape = start_cid.upper() in {"ON_AIR_CONTINUE", "ON_AIR", ""}
            try:
                from .pipeline_lease import renew_lease

                renew_lease(
                    instance_id, root=root, owner=lease_owner, purpose=why
                )
            except Exception:
                pass
            started = start_on_air_record(
                instance_id=instance_id,
                minutes=minutes,
                channel_id=start_cid,
                detach=True,
                root=root,
                # Same-pipeline open/identity already proved intent — do not
                # refuse on a missing open_receipt file (orphan gate).
                skip_off_air_gate=rescue_tape
                or bool((opened or {}).get("ok"))
                or identity_match,
            )
            steps.append(
                {
                    "step": "start_record",
                    "ok": bool((started or {}).get("ok")),
                    "pid": (started or {}).get("pid"),
                    "channel_id": start_cid,
                    "error": (started or {}).get("error"),
                    "unverified": unverified_rescue
                    or start_cid.upper() in {"ON_AIR_CONTINUE", "ON_AIR", ""},
                }
            )
            # Session-bound stamp only when named open proved and take started.
            # LOCAL_FLAGSHIP: defer stamp to seat_agent after PLAYER_PLACES proof —
            # early open_ok stamps (WEHT/guide) caused false holds + retune thrash.
            start_u = start_cid.upper()
            defer_local_stamp = (
                start_u.endswith("_LOCAL_FLAGSHIP") or "LOCAL_FLAGSHIP" in start_u
            )
            if (
                bool((started or {}).get("ok"))
                and open_ok
                and not unverified_rescue
                and start_u not in {"", "ON_AIR", "ON_AIR_CONTINUE"}
            ):
                if defer_local_stamp:
                    steps.append(
                        {
                            "step": "stamp_deferred_local",
                            "ok": True,
                            "channel_id": start_cid,
                            "why": "await_seat_agent_player_proof",
                        }
                    )
                else:
                    try:
                        from .heartbeat_fix import stamp_verified_channel
                        from .recording_schedule import session_id_matches_channel

                        sid = str(
                            (started or {}).get("session_id")
                            or (started or {}).get("starting_session_id")
                            or ""
                        )
                        via = "identity_match" if identity_match else "open_ok"
                        # Refuse stamp of named channel onto ON_AIR filler session.
                        if (
                            start_u not in {"", "ON_AIR", "ON_AIR_CONTINUE"}
                            and sid
                            and not session_id_matches_channel(sid, start_cid)
                        ):
                            steps.append(
                                {
                                    "step": "stamp_refused_filler",
                                    "ok": False,
                                    "session_id": sid,
                                    "channel_id": start_cid,
                                    "why": "named_want_on_on_air_session",
                                }
                            )
                        else:
                            stamped = stamp_verified_channel(
                                instance_id,
                                start_cid,
                                root=root,
                                via=via,
                                session_id=sid or None,
                                identity={
                                    "ui_kind": (opened or {}).get("ui_kind")
                                    or ident_ui
                                    or "player_fullscreen",
                                    "selected_title": (opened or {}).get(
                                        "selected_title"
                                    )
                                    or (opened or {}).get("channel_title"),
                                    "network": (opened or {}).get("network"),
                                    "calls": (opened or {}).get("calls"),
                                    "local_network": (opened or {}).get("network"),
                                    "local_calls": (opened or {}).get("calls"),
                                },
                                require_identity=True,
                            )
                            steps.append({"step": "stamp_verified_channel", **stamped})
                    except Exception as exc:  # noqa: BLE001
                        steps.append(
                            {
                                "step": "stamp_verified_channel",
                                "ok": False,
                                "error": str(exc),
                            }
                        )
                if schedule_contract and not defer_local_stamp:
                    try:
                        from .desk_freeze import clear_schedule_open_fails

                        clear_schedule_open_fails(instance_id, root=root)
                    except Exception:
                        pass

    try:
        from .pipeline_lease import release_lease

        release_lease(instance_id, root=root, owner=lease_owner)
    except Exception:
        pass

    ok = bool((started or {}).get("ok")) if want_record else bool(stopped.get("ok"))
    return {
        "ok": ok,
        "why": why,
        "stopped": stopped,
        "recovered": recovered,
        "opened": opened,
        "motion": {
            "picture_moving": picture_moving,
            "frozen_now": motion.get("frozen_now"),
            "mean_diff": motion.get("mean_diff"),
            "slate_ok": slate_ok,
            "proof_ok": proof_ok,
            "identity_match": identity_match,
            "unverified_rescue": unverified_rescue,
        },
        "started": started,
        "session_id_before": session_id_before or None,
        "channel_id": cid,
        "steps": steps,
    }


def instance_tick(
    instance_id: str,
    *,
    root: Path | None = None,
    minutes: float = DEFAULT_MINUTES,
    want_record: bool = True,
    allow_recover: bool = True,
    allow_vision: bool = True,
    recover_budget: list[int] | None = None,
    restart_budget: list[int] | None = None,
) -> dict[str, Any]:
    """One instance command center: probe → status → hold or one triage dispatch."""
    root = ensure_data_layout(root)
    steps: list[dict[str, Any]] = []
    recover_budget = recover_budget if recover_budget is not None else [MAX_RECOVERIES_PER_TICK]
    restart_budget = restart_budget if restart_budget is not None else [1]

    def _can_recover() -> bool:
        return bool(allow_recover and recover_budget[0] > 0)

    def _spend_recover() -> None:
        recover_budget[0] = max(0, recover_budget[0] - 1)

    def _can_restart() -> bool:
        return bool(restart_budget[0] > 0)

    def _spend_restart() -> None:
        restart_budget[0] = max(0, restart_budget[0] - 1)

    lock = get_lock("streamers", instance_id, root)
    if lock:
        # Command center for locked takes:
        #   probe → status → green hold OR one triage dispatch (see who fixed/broke).
        # Do NOT pile freeze-fix + frame-watch-recover + force heartbeat here.
        sid = str(lock.get("session_id") or "")
        named_job = bool(lock.get("job_id")) and "ON_AIR" not in sid.upper()
        freeze: dict[str, Any] = {}

        # Observe-only freeze clock (no recover) — triage owns fixes.
        try:
            from .desk_freeze import run_desk_freeze_gate

            freeze = run_desk_freeze_gate(
                instance_id,
                root=root,
                allow_recover=False,
            )
            steps.extend(list(freeze.get("steps") or []))
            if freeze.get("frozen_now") or freeze.get("needs_recover"):
                steps.append(
                    {
                        "step": "freeze_observed",
                        "frozen_now": freeze.get("frozen_now"),
                        "freeze_age_s": freeze.get("freeze_age_s"),
                        "stuck_reason": freeze.get("stuck_reason"),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            steps.append({"step": "desk_freeze_probe", "ok": False, "error": str(exc)})
            freeze = {}

        # Live take: no open-snap / chrome dump — ADB dump contended stills and
        # soft identity (NEWS ticker) promoted retune → fix_channel → guide.
        watch: dict[str, Any] = {"ok": True, "skipped": True, "reason": "capture_live"}
        steps.append(
            {
                "step": "busy_snap",
                "ok": True,
                "skipped": True,
                "reason": "capture_live_no_adb_snap",
            }
        )

        health = identity_on_air_health(
            instance_id, root=root, session_id=sid or None, save_shot=False
        )
        steps.append(
            {
                "step": "busy_identity_probe",
                "ok": health.get("ok"),
                "reason": health.get("reason"),
                "identity": health.get("identity"),
            }
        )
        _emit_desk_receipt(
            "busy_identity",
            instance_id=instance_id,
            ok=bool(health.get("ok")),
            detail=str(health.get("reason") or ""),
            extra={"session_id": sid, "identity": health.get("identity")},
            root=root,
        )

        try:
            from .touch_channel import (
                evaluate_player_status,
                load_assignment_for_instance,
                refresh_assignment_on_correct,
            )

            assignment = load_assignment_for_instance(instance_id, root=root)
            sid_live = str(lock.get("session_id") or "")
            assignment = refresh_assignment_on_correct(
                assignment,
                identity=(health.get("identity") or {}),
                recording=bool(sid_live) and not sid_live.startswith("starting_"),
                instance_id=instance_id,
                root=root,
                persist=True,
            )
            hb_reason = str(health.get("reason") or "")
            # Only aged freeze (needs_recover) is proven — a single bad screencap
            # sets frozen_now and used to promote picture_frozen → fix_picture.
            if freeze.get("needs_recover") or freeze.get("sick"):
                hb_reason = str(freeze.get("stuck_reason") or "picture_frozen")
                health = {
                    **health,
                    "ok": False,
                    "reason": "picture_frozen"
                    if freeze.get("needs_recover")
                    else "picture_sick",
                }
            elif freeze.get("frozen_now"):
                hb_reason = hb_reason or "freeze_observed"
            player_status = evaluate_player_status(
                assignment=assignment,
                lock=lock,
                health=health,
                heartbeat_reason=hb_reason,
                schedule_action=str((assignment or {}).get("action") or "") or None,
                ui_kind=str(
                    (health.get("probe") or {}).get("ui_kind")
                    or (watch.get("parsed") or {}).get("kind")
                    or ""
                )
                or None,
            )
            steps.append(
                {
                    "step": "player_status",
                    "status": player_status.get("status"),
                    "why": player_status.get("why"),
                    "touch_channel": player_status.get("touch_channel"),
                    "hands_off": player_status.get("hands_off"),
                    "triage_need": player_status.get("triage_need"),
                }
            )
            log_decision(
                "player_status",
                instance_id=instance_id,
                ok=player_status.get("status") == "green",
                detail=str(player_status.get("why") or ""),
                extra={**player_status, "named_job": named_job},
                root=root,
            )
        except Exception as exc:  # noqa: BLE001
            assignment = {}
            player_status = {
                "status": "yellow",
                "touch_channel": False,
                "hands_off": True,
                "why": str(exc),
                "triage_need": "wait_observe",
            }
            steps.append({"step": "player_status", "ok": False, "error": str(exc)})

        triage_need = str(player_status.get("triage_need") or "")
        triage_receipt = None
        # Aged freeze OR flap/low-motion sick (outside cooldown) on a locked take.
        proven_freeze = bool(freeze.get("needs_recover"))
        if proven_freeze and bool(player_status.get("recording")):
            try:
                from .desk_freeze import recover_allowed

                if not recover_allowed(instance_id, root=root).get("allowed"):
                    steps.append(
                        {
                            "step": "restart_frozen_take",
                            "ok": False,
                            "skipped": True,
                            "reason": "recover_gate",
                        }
                    )
                    return {
                        "instance_id": instance_id,
                        "ok": True,
                        "busy": True,
                        "lock": lock,
                        "health": health,
                        "player_status": player_status,
                        "triage_need": triage_need,
                        "triage": None,
                        "started": None,
                        "steps": steps,
                        "action": "recover_hold",
                    }
            except Exception:
                pass
            channel_id = str(
                (assignment or {}).get("channel_id") or "ON_AIR_CONTINUE"
            )
            why = str(freeze.get("stuck_reason") or "picture_frozen")
            if int(freeze.get("escalate_level") or 0) >= 2:
                why = f"escalate:{why}"
            if not _can_restart():
                steps.append(
                    {
                        "step": "restart_frozen_take",
                        "ok": False,
                        "skipped": True,
                        "reason": "restart_budget",
                    }
                )
                return {
                    "instance_id": instance_id,
                    "ok": True,
                    "busy": True,
                    "lock": lock,
                    "health": health,
                    "player_status": player_status,
                    "triage_need": triage_need,
                    "triage": None,
                    "started": None,
                    "steps": steps,
                    "action": "restart_hold_budget",
                    "recover_budget_left": recover_budget[0],
                }
            restarted = restart_frozen_take(
                instance_id,
                root=root,
                minutes=minutes,
                channel_id=channel_id,
                why=why,
                want_record=want_record,
            )
            # Spend only when the box was actually mutated (not gate/cooldown skip).
            if not restarted.get("skipped"):
                _spend_restart()
            steps.append({"step": "restart_frozen_take", **restarted})
            log_decision(
                "restart_frozen_take",
                instance_id=instance_id,
                ok=bool(restarted.get("ok")),
                detail=str(freeze.get("stuck_reason") or "picture_frozen"),
                extra=restarted,
                root=root,
            )
            return {
                "instance_id": instance_id,
                "ok": True,
                "busy": True,
                "lock": get_lock("streamers", instance_id, root),
                "health": health,
                "player_status": player_status,
                "triage_need": "fix_picture",
                "triage": None,
                "started": restarted.get("started"),
                "steps": steps,
                "action": (
                    "restarted_frozen_take"
                    if restarted.get("ok")
                    else "restart_frozen_take_failed"
                ),
                "recover_budget_left": recover_budget[0],
            }
        # Board contract unmet while tape runs → one stop+open+restart on
        # the scheduled channel (not ADB nav under a live lock).
        if (
            want_record
            and player_status.get("recording")
            and not bool(player_status.get("on_correct_channel"))
            and triage_need == "fix_channel"
            and not bool((assignment or {}).get("no_board_contract"))
        ):
            channel_id = str(
                (assignment or {}).get("channel_id") or "ON_AIR_CONTINUE"
            )
            if channel_id.upper() in {"", "ON_AIR", "ON_AIR_CONTINUE"}:
                steps.append(
                    {
                        "step": "retune_to_schedule",
                        "ok": True,
                        "skipped": True,
                        "reason": "filler_channel_no_contract",
                    }
                )
                return {
                    "instance_id": instance_id,
                    "ok": True,
                    "busy": True,
                    "lock": lock,
                    "health": health,
                    "player_status": player_status,
                    "triage_need": triage_need,
                    "triage": None,
                    "started": None,
                    "steps": steps,
                    "action": "hold_no_board_contract",
                }
            # Always schedule_* so cooldown bypass / no-storm apply; OCR in detail.
            why_retune = "schedule_retune"
            if not _can_restart():
                steps.append(
                    {
                        "step": "retune_to_schedule",
                        "ok": False,
                        "skipped": True,
                        "reason": "restart_budget",
                    }
                )
                return {
                    "instance_id": instance_id,
                    "ok": True,
                    "busy": True,
                    "lock": lock,
                    "health": health,
                    "player_status": player_status,
                    "triage_need": "fix_channel",
                    "triage": None,
                    "started": None,
                    "steps": steps,
                    "action": "retune_hold_budget",
                    "recover_budget_left": recover_budget[0],
                }
            restarted = restart_frozen_take(
                instance_id,
                root=root,
                minutes=minutes,
                channel_id=channel_id,
                why=why_retune,
                want_record=want_record,
            )
            if not restarted.get("skipped"):
                _spend_restart()
            steps.append({"step": "retune_to_schedule", **restarted})
            log_decision(
                "retune_to_schedule",
                instance_id=instance_id,
                ok=bool(restarted.get("ok")),
                detail=str(player_status.get("why") or why_retune),
                extra=restarted,
                root=root,
            )
            return {
                "instance_id": instance_id,
                "ok": True,
                "busy": True,
                "lock": get_lock("streamers", instance_id, root),
                "health": health,
                "player_status": player_status,
                "triage_need": "fix_channel",
                "triage": None,
                "started": restarted.get("started"),
                "steps": steps,
                "action": (
                    "retuned_to_schedule"
                    if restarted.get("ok")
                    else "retune_to_schedule_failed"
                ),
                "recover_budget_left": recover_budget[0],
            }
        # Live lock → suppress soft OCR "fullscreen" noise only.
        # Proven windowed chrome (tiny_preview / player_chrome / guide / search)
        # must still punch FS — that was Wheel-of-Fortune letterbox while tape ran.
        if player_status.get("recording") and triage_need == "fix_fullscreen":
            ui_now = str(player_status.get("ui_kind") or "").lower()
            why_now = str(player_status.get("why") or "").lower()
            proven_windowed = ui_now in {
                "tiny_preview",
                "player_chrome",
                "guide",
                "guide_rail",
                "section_grid",
                "search_ui",
                "search_hub",
                "bluestacks_home",
            } or why_now in {"not_fullscreen", "tiny_preview"} or "not_fullscreen" in why_now
            if not proven_windowed:
                steps.append(
                    {
                        "step": "hold_recording",
                        "why": "capture_live_no_touch",
                        "was_need": triage_need,
                    }
                )
                triage_need = "wait_observe"
        elif (
            player_status.get("recording")
            and triage_need == "fix_channel"
            and bool(player_status.get("on_correct_channel"))
        ):
            steps.append(
                {
                    "step": "hold_recording",
                    "why": "on_correct_soft_channel_noise",
                    "was_need": triage_need,
                }
            )
            triage_need = "wait_observe"
        if player_status.get("status") == "green":
            steps.append({"step": "hold_green", "why": player_status.get("why")})
            action = "hold_green"
        elif triage_need in {"wait_observe", "none", ""}:
            steps.append(
                {
                    "step": "wait_observe",
                    "why": player_status.get("why"),
                    "status": player_status.get("status"),
                }
            )
            action = "wait_observe"
            # Always-record: a lock without a live take must still start tape.
            # starting_* means a boot is already in flight — do not double-start.
            lock_sid_now = str(
                (get_lock("streamers", instance_id, root) or {}).get("session_id")
                or (lock or {}).get("session_id")
                or ""
            )
            if (
                want_record
                and not bool(player_status.get("recording"))
                and bool(health.get("ok"))
                and not lock_sid_now.startswith("starting_")
            ):
                board_cid = str(
                    (assignment or {}).get("channel_id") or ""
                ) or "ON_AIR_CONTINUE"
                started = start_on_air_record(
                    instance_id=instance_id,
                    minutes=minutes,
                    channel_id=board_cid,
                    detach=True,
                    root=root,
                )
                steps.append(
                    {
                        "step": "start_record_policy",
                        "ok": bool(started.get("ok")),
                        "pid": started.get("pid"),
                        "channel_id": board_cid,
                        "forced_by": "always_record_policy",
                    }
                )
                action = (
                    "recording_started"
                    if started.get("ok")
                    else "record_failed_after_wait_observe"
                )
        elif not _can_recover():
            steps.append(
                {
                    "step": "triage_deferred",
                    "need": triage_need,
                    "reason": "recover_budget_or_gate",
                }
            )
            action = f"triage_deferred_{triage_need}"
        else:
            from .triage_command import dispatch_triage

            if triage_need not in {"wait_observe", "none", "start_record"}:
                _spend_recover()
            # Live take: no soft nav/punch. Board retune is handled above via
            # restart_frozen_take — remaining fix_channel is unlocked boxes only.
            allow_touch = bool(player_status.get("touch_channel")) and not bool(
                player_status.get("recording")
            )
            if triage_need == "start_record":
                allow_touch = False
            triage_receipt = dispatch_triage(
                instance_id,
                root=root,
                minutes=minutes,
                want_record=want_record,
                allow_touch=allow_touch,
                player_status={**player_status, "triage_need": triage_need},
                before={
                    "health_ok": bool(health.get("ok")),
                    "reason": health.get("reason"),
                    "ui_kind": (health.get("probe") or {}).get("ui_kind"),
                    "status": player_status.get("status"),
                    "triage_need": triage_need,
                    "on_correct_channel": player_status.get("on_correct_channel"),
                    "recording": player_status.get("recording"),
                    "player_status": player_status,
                    "health": health,
                    "assignment": assignment,
                    "lock": lock,
                },
            )
            steps.append(
                {
                    "step": "triage_dispatch",
                    "need": triage_receipt.get("need"),
                    "outcome": triage_receipt.get("outcome"),
                    "subroutine": triage_receipt.get("subroutine"),
                    "root_cause": triage_receipt.get("root_cause"),
                    "ok": triage_receipt.get("ok"),
                    "status_after": triage_receipt.get("status_after"),
                }
            )
            log_decision(
                "triage_outcome",
                instance_id=instance_id,
                ok=bool(triage_receipt.get("ok")),
                detail=f"{triage_receipt.get('need')}:{triage_receipt.get('outcome')}",
                extra=triage_receipt,
                root=root,
            )
            action = f"triage_{triage_receipt.get('need')}_{triage_receipt.get('outcome')}"

        return {
            "instance_id": instance_id,
            "ok": True,
            "busy": True,
            "lock": lock,
            "health": health,
            "player_status": player_status,
            "triage_need": triage_need or None,
            "triage": triage_receipt,
            "steps": steps,
            "action": action,
            "recover_budget_left": recover_budget[0],
        }

    # Unlocked instance — same command center (no force-ladder pile-on).
    freeze: dict[str, Any] = {}
    try:
        from .desk_freeze import run_desk_freeze_gate

        freeze = run_desk_freeze_gate(
            instance_id,
            root=root,
            allow_recover=False,
        )
        steps.extend(list(freeze.get("steps") or []))
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "desk_freeze_probe", "ok": False, "error": str(exc)})
        freeze = {}

    snap = _run_module(["open", "snap", "--instance", instance_id], timeout=90.0)
    snap_p = snap.get("parsed") or {}
    kind = snap_p.get("kind") or "unknown"
    steps.append({"step": "snap", "kind": kind, "ok": snap.get("ok")})
    watch_parsed = {"kind": kind}

    if kind.endswith("_login") or kind in {
        "welcome_login",
        "credentials_login",
        "service_list_login",
    }:
        if _can_recover():
            _spend_recover()
            login = _run_module(
                ["salvation", "login", "--instance", instance_id],
                timeout=180.0,
            )
            steps.append({"step": "salvation_login", "ok": login.get("ok")})
            snap = _run_module(["open", "snap", "--instance", instance_id], timeout=90.0)
            snap_p = snap.get("parsed") or {}
            kind = snap_p.get("kind") or kind
        else:
            steps.append(
                {"step": "salvation_login_skipped", "reason": "recover_budget_exhausted"}
            )

    heartbeat_desk_lock(root)
    health = identity_on_air_health(instance_id, root=root, save_shot=False)
    # Match busy path: only aged/proven freeze, not a single-frame frozen_now.
    if freeze.get("needs_recover"):
        health = {**health, "ok": False, "reason": "picture_frozen"}
    steps.append(
        {
            "step": "identity_on_air_health",
            "ok": health.get("ok"),
            "reason": health.get("reason"),
            "identity": health.get("identity"),
        }
    )

    try:
        from .touch_channel import (
            evaluate_player_status,
            load_assignment_for_instance,
            refresh_assignment_on_correct,
        )

        assignment = load_assignment_for_instance(instance_id, root=root)
        cur_lock = get_lock("streamers", instance_id, root)
        sid_live = str((cur_lock or {}).get("session_id") or "")
        assignment = refresh_assignment_on_correct(
            assignment,
            identity=(health.get("identity") or {}),
            recording=bool(sid_live) and not sid_live.startswith("starting_"),
            instance_id=instance_id,
            root=root,
            persist=True,
        )
        player_status = evaluate_player_status(
            assignment=assignment,
            lock=cur_lock,
            health=health,
            heartbeat_reason=str(health.get("reason") or ""),
            schedule_action=str((assignment or {}).get("action") or "") or None,
            ui_kind=str(kind or (health.get("probe") or {}).get("ui_kind") or "") or None,
        )
        steps.append(
            {
                "step": "player_status",
                "status": player_status.get("status"),
                "why": player_status.get("why"),
                "triage_need": player_status.get("triage_need"),
                "touch_channel": player_status.get("touch_channel"),
            }
        )
    except Exception as exc:  # noqa: BLE001
        assignment = {}
        cur_lock = get_lock("streamers", instance_id, root)
        player_status = {
            "status": "yellow",
            "touch_channel": False,
            "hands_off": True,
            "why": str(exc),
            "triage_need": "wait_observe",
        }
        steps.append({"step": "player_status", "ok": False, "error": str(exc)})

    triage_need = str(player_status.get("triage_need") or "")
    triage_receipt = None
    started = None

    if player_status.get("status") == "green":
        steps.append({"step": "hold_green", "why": player_status.get("why")})
        action = "hold_green"
    elif (
        want_record
        and triage_need == "fix_channel"
        and not bool(player_status.get("on_correct_channel"))
    ):
        # Board unmet unlocked: open+tape via restart pipeline (not ADB reopen).
        board_cid = str((assignment or {}).get("channel_id") or "") or "ON_AIR_CONTINUE"
        board_action = str((assignment or {}).get("action") or "").lower()
        # Dump-blind / board hold while filler live — never schedule_open thrash.
        if board_action == "hold" or str((assignment or {}).get("decision_why") or "") == "recording_dump_blind_hold":
            steps.append(
                {
                    "step": "schedule_hold_dump_blind",
                    "ok": True,
                    "channel_id": board_cid,
                    "why": (assignment or {}).get("decision_why") or "board_action_hold",
                }
            )
            action = "hold_dump_blind"
            started = None
        elif not _can_restart():
            steps.append(
                {
                    "step": "schedule_open_unlocked",
                    "ok": False,
                    "skipped": True,
                    "reason": "restart_budget",
                }
            )
            action = "retune_hold_budget"
            started = None
        else:
            if _can_recover():
                _spend_recover()
            started = restart_frozen_take(
                instance_id,
                root=root,
                minutes=minutes,
                channel_id=board_cid,
                why="schedule_open",
                want_record=True,
            )
            if not started.get("skipped"):
                _spend_restart()
            steps.append({"step": "schedule_open_unlocked", **started})
            log_decision(
                "retune_to_schedule",
                instance_id=instance_id,
                ok=bool(started.get("ok")),
                detail=str(player_status.get("why") or "schedule_open"),
                extra=started,
                root=root,
            )
            action = (
                "retuned_to_schedule"
                if started.get("ok")
                else "retune_to_schedule_failed"
            )
    elif triage_need and _can_recover():
        from .triage_command import dispatch_triage

        if triage_need not in {"wait_observe", "none"}:
            _spend_recover()
        triage_receipt = dispatch_triage(
            instance_id,
            root=root,
            minutes=minutes,
            want_record=want_record,
            allow_touch=bool(player_status.get("touch_channel"))
            or triage_need == "start_record",
            player_status=player_status,
            before={
                "health_ok": bool(health.get("ok")),
                "reason": health.get("reason"),
                "ui_kind": kind,
                "status": player_status.get("status"),
                "triage_need": triage_need,
                "on_correct_channel": player_status.get("on_correct_channel"),
                "recording": player_status.get("recording"),
                "player_status": player_status,
                "health": health,
                "assignment": assignment,
                "lock": cur_lock,
            },
        )
        steps.append(
            {
                "step": "triage_dispatch",
                "need": triage_receipt.get("need"),
                "outcome": triage_receipt.get("outcome"),
                "subroutine": triage_receipt.get("subroutine"),
                "root_cause": triage_receipt.get("root_cause"),
                "ok": triage_receipt.get("ok"),
            }
        )
        log_decision(
            "triage_outcome",
            instance_id=instance_id,
            ok=bool(triage_receipt.get("ok")),
            detail=f"{triage_receipt.get('need')}:{triage_receipt.get('outcome')}",
            extra=triage_receipt,
            root=root,
        )
        after_status = triage_receipt.get("after_player_status") or {}
        if triage_need == "start_record" and triage_receipt.get("outcome") == "fixed":
            started = {
                "ok": True,
                "session_id": (triage_receipt.get("action") or {}).get("session_id"),
                "pid": (triage_receipt.get("action") or {}).get("pid"),
            }
        # Always-record: if still not taping after triage, start — including
        # when triage was wait_observe / yellow but health says picture is up.
        elif want_record and not bool(after_status.get("recording")) and (
            after_status.get("status") == "green"
            or after_status.get("triage_need") == "start_record"
            or (
                bool(health.get("ok"))
                and triage_need in {"wait_observe", "start_record", "none", ""}
            )
        ):
            board_cid = str((assignment or {}).get("channel_id") or "") or "ON_AIR_CONTINUE"
            board_action = str((assignment or {}).get("action") or "").lower()
            # Unknown stamp ≠ correct (match evaluate_player_status).
            need_open = (
                (assignment or {}).get("on_correct_channel") is not True
            ) or board_action in {
                "retune",
                "open",
            }
            if board_action == "hold":
                need_open = False
            if need_open and board_cid.upper() not in {"", "ON_AIR", "ON_AIR_CONTINUE"}:
                started = restart_frozen_take(
                    instance_id,
                    root=root,
                    minutes=minutes,
                    channel_id=board_cid,
                    why="schedule_open",
                    want_record=True,
                )
                steps.append(
                    {
                        "step": "schedule_open_after_triage",
                        "ok": bool(started.get("ok")),
                        "channel_id": board_cid,
                        "forced_by": "board_contract",
                    }
                )
            else:
                started = start_on_air_record(
                    instance_id=instance_id,
                    minutes=minutes,
                    channel_id=board_cid,
                    detach=True,
                    root=root,
                )
                steps.append(
                    {
                        "step": "start_record_after_triage",
                        "ok": bool(started.get("ok")),
                        "pid": started.get("pid"),
                        "forced_by": "always_record_policy",
                    }
                )
        action = f"triage_{triage_receipt.get('need')}_{triage_receipt.get('outcome')}"
    elif want_record and (
        health.get("ok")
        or (
            (assignment or {}).get("on_correct_channel") is not True
            and str((assignment or {}).get("channel_id") or "")
        )
    ):
        board_cid = str((assignment or {}).get("channel_id") or "") or "ON_AIR_CONTINUE"
        board_action = str((assignment or {}).get("action") or "").lower()
        need_open = (
            (assignment or {}).get("on_correct_channel") is not True
        ) or board_action in {"retune", "open"}
        if board_action == "hold":
            need_open = False
        if need_open and board_cid.upper() not in {"", "ON_AIR", "ON_AIR_CONTINUE"}:
            started = restart_frozen_take(
                instance_id,
                root=root,
                minutes=minutes,
                channel_id=board_cid,
                why="schedule_open",
                want_record=True,
            )
            steps.append(
                {
                    "step": "schedule_open",
                    "ok": bool(started.get("ok")),
                    "channel_id": board_cid,
                }
            )
            action = "retuned_to_schedule" if started.get("ok") else "retune_to_schedule_failed"
        else:
            started = start_on_air_record(
                instance_id=instance_id,
                minutes=minutes,
                channel_id=board_cid,
                detach=True,
                root=root,
            )
            steps.append(
                {
                    "step": "start_record",
                    "ok": bool(started.get("ok")),
                    "pid": started.get("pid"),
                }
            )
            action = "recording_started" if started.get("ok") else "record_failed"
    else:
        action = "watch_only" if not want_record else f"triage_deferred_{triage_need}"

    return {
        "instance_id": instance_id,
        "ok": True,
        "busy": False,
        "kind": kind,
        "health": health,
        "player_status": player_status,
        "triage_need": triage_need or None,
        "triage": triage_receipt,
        "watch": watch_parsed,
        "started": started,
        "action": action,
        "steps": steps,
        "recover_budget_left": recover_budget[0],
    }


def tick(
    *,
    root: Path | None = None,
    max_streams: int | None = None,
    minutes: float = DEFAULT_MINUTES,
    run_schedule: bool = True,
) -> dict[str, Any]:
    """Full desk cron pass — single-flight + preflight gates."""
    root = ensure_data_layout(root)
    tick_started = time.time()
    try:
        # 1-min desk cron: finish before the next minute so IgnoreNew does not
        # turn "every minute" back into an 8-minute crawl. Override via env.
        tick_budget_s = float(os.environ.get("OHUSH_DESK_TICK_BUDGET_S") or 55)
    except ValueError:
        tick_budget_s = 55.0
    deadline = tick_started + max(45.0, tick_budget_s)

    def _over_budget() -> bool:
        return time.time() >= deadline

    max_streams = int(max_streams if max_streams is not None else _desk_max_streams())
    # Scale recover/vision with enabled fleet — not just DESK_MAX.
    # heartbeat_scan + hush_todo_work each burn a slot; instance_tick needs its own
    # or _1/_3 sit broken while the board only "bumps" the same todo forever.
    enabled_n = len(enabled_streamers(root))
    recover_budget_n = max(
        MAX_RECOVERIES_PER_TICK,
        max_streams,
        enabled_n + 2,  # +2 for scan + todo without starving per-instance fixes
    )
    vision_budget_n = max(MAX_VISION_PER_TICK, max_streams, enabled_n)
    sched = schedule_window()
    want_record = bool(sched.get("do_record"))
    record_policy: dict[str, Any] = {}
    try:
        from .record_policy import evaluate_record_policy

        record_policy = evaluate_record_policy(root=root)
        # Always-record outside 02–06 unless password exception. Label window
        # and live-sports preempt still come from schedule_window.
        if record_policy.get("must_record"):
            want_record = True
        elif record_policy.get("label_window"):
            want_record = bool(sched.get("do_record"))  # False unless live preempt
        elif record_policy.get("exception"):
            want_record = False
    except Exception as exc:  # noqa: BLE001
        record_policy = {"ok": False, "error": str(exc)}
    try:
        from .capture_pause import is_paused

        pause = is_paused(root)
        if pause.get("active"):
            # Pause/booth only count if password exception covers record-off,
            # or we are inside the label window (pattern allows record-off).
            if record_policy.get("label_window") or record_policy.get("exception"):
                want_record = False
            elif not record_policy.get("must_record"):
                want_record = False
            else:
                # Stale pause without password exception — ignore for tape.
                pause = {
                    **pause,
                    "ignored_by_policy": True,
                    "detail": "always_record_requires_password_exception",
                }
    except Exception:
        pause = {"active": False, "booth": False}

    out: dict[str, Any] = {
        "ok": True,
        "checked_utc": _now(),
        "schedule": sched,
        "max_streams": max_streams,
        "want_record": want_record,
        "capture_pause": pause,
        "record_policy": record_policy,
        "steps": [],
        "instances": [],
        "guard": {},
    }
    if record_policy:
        out["steps"].append(
            {
                "step": "record_policy",
                "must_record": record_policy.get("must_record"),
                "label_window": record_policy.get("label_window"),
                "why": record_policy.get("why"),
                "exception": bool(record_policy.get("exception")),
            }
        )

    # Emergency stop file — do not ADB / re-enable tasks / thrash Cursor terminals.
    try:
        from .ohush_tasks import desk_cron_held

        hold = desk_cron_held(root)
        if hold:
            out["skipped"] = True
            out["reason"] = "desk_cron_hold"
            out["hold"] = hold
            out["steps"].append({"step": "skip_desk_cron_hold", "hold": hold})
            board_path(root).write_text(
                "\n".join(
                    [
                        "# Desk orchestrator",
                        "",
                        f"Skipped `{_now()}` — **desk_cron_hold** active.",
                        "",
                        f"Why: {hold.get('why') or hold}",
                        "",
                        "Remove `indexes/desk_cron_hold.json` to resume.",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            out["board"] = str(board_path(root))
            _append(out, root)
            return out
    except Exception as exc:  # noqa: BLE001
        out["steps"].append({"step": "desk_cron_hold_check", "ok": False, "error": str(exc)})

    try:
        from .ohush_tasks import ensure_ohush_tasks_enabled

        heal = ensure_ohush_tasks_enabled(root=root)
        out["steps"].append(
            {
                "step": "ensure_ohush_tasks",
                "ok": bool(heal.get("ok")),
                "reenabled": heal.get("reenabled") or [],
            }
        )
    except Exception as exc:  # noqa: BLE001
        out["steps"].append({"step": "ensure_ohush_tasks", "ok": False, "error": str(exc)})

    # Open mutex: one guide/nav open owns ADB — desk must not dump alongside it.
    try:
        from .open_mutex import skip_adb_reason

        mutex_why = skip_adb_reason(None, root=root)
    except Exception:
        mutex_why = None
    if mutex_why:
        out["skipped"] = True
        out["reason"] = mutex_why
        out["steps"].append({"step": "skip_open_mutex", "reason": mutex_why})
        board_path(root).write_text(
            "\n".join(
                [
                    "# Desk orchestrator",
                    "",
                    f"Skipped `{_now()}` — **open mutex held** (single-writer ADB).",
                    "",
                    f"Reason: `{mutex_why}`",
                    "",
                    "No Streamers ADB from desk until the open finishes or TTL expires.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        out["board"] = str(board_path(root))
        _append(out, root)
        return out

    # Handshake: agent booth hold = desk must not touch Streamers ADB at all.
    if pause.get("active") and pause.get("booth"):
        out["skipped"] = True
        out["reason"] = "booth_held"
        out["steps"].append(
            {
                "step": "skip_booth_hold",
                "owner": pause.get("owner"),
                "why": pause.get("why"),
                "set_utc": pause.get("set_utc"),
            }
        )
        board_path(root).write_text(
            "\n".join(
                [
                    "# Desk orchestrator",
                    "",
                    f"Skipped `{_now()}` — **booth held** (handshake lock).",
                    "",
                    f"Owner: `{pause.get('owner') or 'agent'}`",
                    f"Why: {pause.get('why')}",
                    f"Since: `{pause.get('set_utc')}`",
                    "",
                    "No Streamers ADB from desk until `capture_pause off`.",
                    "Board: `indexes/HANDOFF.md`",
                    "",
                    f"```json\n{json.dumps(pause, indent=2)}\n```",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        out["board"] = str(board_path(root))
        _append(out, root)
        return out

    # Free clones stuck behind dead capture PIDs before scheduling / recording.
    try:
        from .locks import reclaim_dead_locks

        dropped = reclaim_dead_locks(root)
        if dropped:
            out["steps"].append({"step": "reclaim_dead_locks", "dropped": len(dropped)})
    except Exception as exc:  # noqa: BLE001
        out["steps"].append({"step": "reclaim_dead_locks", "ok": False, "error": str(exc)})

    got, lock_info = acquire_desk_lock(root)
    out["guard"]["lock"] = lock_info
    if not got:
        out["ok"] = True  # not a crash — intentional skip
        out["skipped"] = True
        out["reason"] = "single_flight_busy"
        out["steps"].append({"step": "skip_overlap", "holder": lock_info})
        _append(out, root)
        holder = (lock_info or {}).get("holder") or {}
        reclaim_hint = ""
        if lock_info.get("heartbeat_stale") or holder.get("reclaim_why"):
            reclaim_hint = (
                f"\nHolder heartbeat_stale={lock_info.get('heartbeat_stale')} "
                f"age={lock_info.get('age_sec')}s "
                f"hb_age={lock_info.get('heartbeat_age_sec')}s "
                f"reclaim_why={holder.get('reclaim_why')}.\n"
            )
        # Refresh board lightly
        board_path(root).write_text(
            "\n".join(
                [
                    "# Desk orchestrator",
                    "",
                    f"Skipped `{_now()}` — another tick holds the lock.",
                    reclaim_hint,
                    f"```json\n{json.dumps(lock_info, indent=2)}\n```",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return out

    if lock_info.get("reclaim_why"):
        out["steps"].append(
            {
                "step": "reclaimed_hung_tick",
                "ok": True,
                "reclaim_why": lock_info.get("reclaim_why"),
                "reclaimed_from_pid": lock_info.get("reclaimed_from_pid"),
            }
        )

    # Winner of the lock owns the farm — cull any overlapping desk ticks so
    # post-reboot / double-schedule cannot leave seats in guide under lease_held.
    culled = kill_other_desk_ticks(keep_pid=os.getpid(), why="lock_holder_cull")
    if culled.get("killed_n"):
        out["steps"].append({"step": "kill_other_desk_ticks", **culled})

    hb = _DeskHeartbeat(root, interval_s=20.0)
    hb.start()
    try:
        gates = preflight(root, hold_lock=True)
        out["guard"]["preflight"] = gates
        out["steps"].append(
            {
                "step": "preflight",
                "ok": gates.get("ok"),
                "blockers": gates.get("blockers"),
                "warnings": gates.get("warnings"),
            }
        )
        survival_only = False
        if not gates.get("ok"):
            # RAM floor used to abort the whole tick — then search menus sat for
            # hours with nobody calling heartbeat_fix. Survival still runs.
            if gates.get("allow_survival"):
                survival_only = True
                out["steps"].append(
                    {
                        "step": "preflight_survival",
                        "ok": True,
                        "blockers": gates.get("blockers"),
                        "note": "record blocked; vision kept for named locks; heartbeat + park still run",
                    }
                )
            else:
                out["ok"] = True
                out["skipped"] = True
                out["reason"] = "preflight_blocked"
                out["board"] = str(
                    _write_board(out, sched, max_streams, want_record, note="PREFLIGHT BLOCKED")
                )
                _append(out, root)
                return out

        # Overnight label FIRST — before dual-fleet / layout / ADB thrash.
        # A hung seat_agent path used to burn 02–06 with zero verdict spawn.
        overnight_mode_early = str((sched or {}).get("mode") or "").startswith(
            "overnight"
        )
        if overnight_mode_early and not pause.get("booth"):
            try:
                from .farm_ops import ensure_overnight_label_running

                early = ensure_overnight_label_running(
                    root,
                    sched=sched,
                    booth=False,
                    source="desk_early",
                )
                out["steps"].append({"step": "overnight_label_early", **early})
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {
                        "step": "overnight_label_early",
                        "ok": False,
                        "error": str(exc),
                    }
                )

        # Parked clones BlueStacks relaunches must not sit black outside heartbeat.
        try:
            from .instances import stop_disabled_instances

            stopped = stop_disabled_instances(root, hard=True)
            if stopped.get("stopped"):
                out["steps"].append(
                    {
                        "step": "stop_disabled",
                        "ok": bool(stopped.get("ok")),
                        "stopped": [
                            s.get("instance_id") or s.get("engine")
                            for s in (stopped.get("stopped") or [])
                        ],
                    }
                )
        except Exception as exc:  # noqa: BLE001
            out["steps"].append({"step": "stop_disabled", "ok": False, "error": str(exc)})

        # Dual fleet is the desk's job when RAM allows — do not wait for a human
        # to run multi-instance ensure-dual while max_streams>=2.
        # Overnight label window: NEVER ensure_dual_fleet. It force-releases
        # farm_label_lock (kills the overnight worker single-flight) and boots
        # HD-Players that overnight_release then stops — labeler looked "down"
        # for ~9.5 of every 10 minutes last night.
        overnight_label_active = (
            str((sched or {}).get("mode") or "").startswith("overnight")
            and not want_record
            and bool((sched or {}).get("do_label"))
        )
        try:
            mem_now = (gates.get("memory") or {}) if isinstance(gates, dict) else {}
            want_dual = int(max_streams) >= 2 and (
                bool(mem_now.get("allow_second_instance"))
                or bool((gates.get("allow_record")))
            )
            if overnight_label_active:
                out["steps"].append(
                    {
                        "step": "ensure_dual_fleet",
                        "ok": True,
                        "skipped": True,
                        "reason": "overnight_label_window",
                        "detail": "keep verdict lock + RAM for labeling; no HD-Player boot",
                    }
                )
            elif want_dual and not survival_only:
                from .multi_instance import ensure_dual_fleet
                from .farm_resources import memory_snapshot as _mem_snap

                # Re-check live RAM — preflight snapshot can be stale mid-tick.
                live_mem = _mem_snap()
                if bool(live_mem.get("allow_second_instance")):
                    # Per-seat launch inside ensure_dual_fleet: a live lock on
                    # P0 must NOT block booting a dead P1 (any_live gate did).
                    dual = ensure_dual_fleet(
                        root=root,
                        launch=True,
                        force=False,
                    )
                    really_launched = [
                        x.get("id")
                        for x in (dual.get("launched") or [])
                        if isinstance(x, dict)
                        and not (x.get("launch") or {}).get("skipped")
                        and not x.get("already_up")
                    ]
                    out["steps"].append(
                        {
                            "step": "ensure_dual_fleet",
                            "ok": bool(dual.get("ok")),
                            "enabled": dual.get("enabled"),
                            "launch": True,
                            "launched": really_launched,
                            "skipped_up": [
                                x.get("id")
                                for x in (dual.get("launched") or [])
                                if isinstance(x, dict)
                                and (
                                    (x.get("launch") or {}).get("skipped")
                                    or x.get("already_up")
                                )
                            ],
                            "notes": dual.get("notes"),
                            "errors": dual.get("errors"),
                            "memory": dual.get("memory"),
                        }
                    )
                    _emit_desk_receipt(
                        "ensure_dual_fleet",
                        ok=bool(dual.get("ok")),
                        detail=",".join(dual.get("enabled") or []),
                        extra={
                            "launched": really_launched,
                            "launch": True,
                            "errors": dual.get("errors"),
                            "notes": dual.get("notes"),
                        },
                        root=root,
                    )
                else:
                    out["steps"].append(
                        {
                            "step": "ensure_dual_fleet",
                            "ok": False,
                            "skipped": True,
                            "reason": "ram_gate",
                            "avail_gb": live_mem.get("avail_gb"),
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            out["steps"].append(
                {"step": "ensure_dual_fleet", "ok": False, "error": str(exc)}
            )

        # Always tile HD-Players so windows never stack / steal clicks from each other.
        # Qt sometimes ignores live MoveWindow — conf is patched every tick; relaunch
        # stuck/overlapping windows at most once per 30 minutes — NEVER while any
        # capture is live or schedule wants record (relaunch yanked P1 off FS).
        try:
            from .adb_gate import any_streamers_capture_live
            from .window_layout import layout_windows

            lay = layout_windows(mode=None, relaunch_stuck=False, root=root)
            need_relaunch = bool(lay.get("overlapping") or lay.get("stuck"))
            relaunched_now = False
            skipped_relaunch_reason = None
            capture_busy = bool(want_record) or any_streamers_capture_live(root)
            if need_relaunch and capture_busy:
                skipped_relaunch_reason = "capture_busy_no_relaunch"
                need_relaunch = False
            if need_relaunch:
                marker = root / "indexes" / "windows_layout_relaunch.json"
                last_u = 0.0
                try:
                    last_u = float(
                        json.loads(marker.read_text(encoding="utf-8")).get("unix") or 0
                    )
                except Exception:
                    last_u = 0.0
                if time.time() - last_u >= 1800:
                    lay = layout_windows(mode=None, relaunch_stuck=True, root=root)
                    relaunched_now = True
                    marker.write_text(
                        json.dumps({"unix": time.time(), "utc": _now()}, indent=2),
                        encoding="utf-8",
                    )
            step_row = {
                "step": "windows_layout",
                "ok": bool(lay.get("ok")),
                "effective_mode": lay.get("effective_mode"),
                "overlapping": lay.get("overlapping"),
                "relaunched": relaunched_now,
                "placed": [
                    {
                        "instance_id": p.get("instance_id"),
                        "moved": p.get("moved"),
                        "w": p.get("w"),
                        "h": p.get("h"),
                    }
                    for p in (lay.get("placed") or [])
                ],
            }
            if skipped_relaunch_reason:
                step_row["skipped_relaunch"] = True
                step_row["reason"] = skipped_relaunch_reason
            out["steps"].append(step_row)
            _emit_desk_receipt(
                "windows_layout",
                ok=bool(lay.get("ok")),
                detail=str(lay.get("effective_mode") or "auto"),
                extra={
                    "placed": step_row.get("placed"),
                    "overlapping": lay.get("overlapping"),
                    "relaunched": [
                        r.get("instance_id") for r in (lay.get("relaunched") or [])
                    ],
                    "skipped_relaunch": skipped_relaunch_reason,
                },
                root=root,
            )
        except Exception as exc:  # noqa: BLE001
            out["steps"].append({"step": "windows_layout", "ok": False, "error": str(exc)})

        want_record = want_record and bool(gates.get("allow_record")) and not survival_only
        allow_recover = bool(gates.get("allow_recover"))
        # Overnight record-off: stop captures + power off Streamers so labeling
        # gets the RAM (do_record=False alone used to leave HD-Players up).
        overnight_mode = str((sched or {}).get("mode") or "").startswith("overnight")
        if overnight_mode and not want_record and not pause.get("booth"):
            # Guide phonebook walk lives HERE only (label window 02–06 ET),
            # once a week max — never during day tape. Run before we power
            # Streamers off so one seat can still answer ADB.
            try:
                from .guide_catalog import mark_night_catalog, night_catalog_due

                if night_catalog_due(root):
                    census_iid = "Nougat32_1"
                    remaining = max(30.0, deadline - time.time() - 20.0)
                    # Cap so labeling still owns the night (short walk, not a dump).
                    gc_timeout = min(180.0, remaining)
                    if gc_timeout >= 60.0 and not _over_budget():
                        gc = _run_module(
                            [
                                "guide-catalog",
                                "parent-census",
                                "--instance",
                                census_iid,
                                "--max-groups",
                                "8",
                            ],
                            timeout=gc_timeout,
                        )
                        mark_night_catalog(
                            root,
                            ok=bool(gc.get("ok")),
                            mode="parent_census",
                            detail={"instance_id": census_iid, "timeout_s": gc_timeout},
                        )
                        out["steps"].append(
                            {
                                "step": "guide_catalog_night",
                                "ok": bool(gc.get("ok")),
                                "window": "overnight_label",
                                "cadence": "weekly",
                                "detail": gc.get("parsed") or gc,
                            }
                        )
                    else:
                        out["steps"].append(
                            {
                                "step": "guide_catalog_night",
                                "ok": True,
                                "skipped": True,
                                "reason": "tick_budget",
                            }
                        )
                else:
                    out["steps"].append(
                        {
                            "step": "guide_catalog_night",
                            "ok": True,
                            "skipped": True,
                            "reason": "weekly_not_due",
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {"step": "guide_catalog_night", "ok": False, "error": str(exc)}
                )
            # Idempotent keep-alive (desk_early already ran; tape_watchdog may too).
            try:
                from .farm_ops import ensure_overnight_label_running

                kept = ensure_overnight_label_running(
                    root,
                    sched=sched,
                    booth=False,
                    source="desk",
                )
                release = kept.get("release") or {}
                worker = kept.get("worker") or {}
                out["steps"].append(
                    {
                        "step": "overnight_release_streams",
                        "ok": bool(release.get("ok", True)),
                        "skipped": release.get("skipped"),
                        "reason": release.get("reason"),
                        "stopped_jobs": len(release.get("stopped_jobs") or []),
                        "stopped_instances": len(release.get("stopped_instances") or []),
                        "released_locks": len(release.get("released_locks") or []),
                    }
                )
                if worker.get("busy"):
                    out["steps"].append(
                        {
                            "step": "overnight_verdict_busy",
                            "ok": True,
                            "lock": worker.get("lock"),
                        }
                    )
                else:
                    out["steps"].append(
                        {"step": "overnight_verdict_spawn", **worker}
                    )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {
                        "step": "overnight_verdict_spawn",
                        "ok": False,
                        "error": str(exc),
                    }
                )
        # Sensible mode split: if we are not recording, do not retune / dump / jiggle.
        # Overnight label + owner booth already set want_record=False; keep hands off TV.
        if not want_record:
            allow_recover = False
            out["steps"].append(
                {
                    "step": "tv_hands_off",
                    "reason": "want_record_false",
                    "detail": "Label/overnight/pause — no Streamers retune until capture is wanted",
                }
            )
        # Survival must not re-load Ollama under RAM abort (see preflight).
        allow_vision_gate = bool(gates.get("allow_vision"))
        recover_budget = [recover_budget_n]
        vision_budget = [vision_budget_n if allow_vision_gate else 0]
        if survival_only:
            out["survival_only"] = True
            out["steps"].append(
                {
                    "step": "survival_vision_policy",
                    "allow_vision": allow_vision_gate,
                    "named_capture_lock": gates.get("named_capture_lock"),
                    "note": (
                        "record blocked; vision on only if free RAM clears floor"
                        if allow_vision_gate
                        else "record blocked; vision off under RAM pressure"
                    ),
                }
            )
            # Not enough free RAM for wanted streams → soft-recycle / reboot.
            # Email only after ~10 min of the same survival failure (1-min desk).
            try:
                mem = (gates.get("memory") or {}) if isinstance(gates, dict) else {}
                avail = float(mem.get("avail_gb") or 0)
                want_n = int(max_streams or _desk_max_streams() or 2)
                streak_row = _bump_desk_notify_streak(
                    "desk_ram_starved", active=True, root=root
                )
                n: dict[str, Any] = {
                    "ok": True,
                    "skipped": True,
                    "reason": f"streak_{streak_row.get('streak')}_lt_{DESK_NOTIFY_STREAK_MIN}",
                }
                if streak_row.get("should_email"):
                    from .notify import notify

                    detail = (
                        f"Desk RAM starved for {want_n} stream(s): "
                        f"avail={avail:.2f}GB < floor={MIN_RAM_GB}GB "
                        f"for {streak_row.get('streak')}m. "
                        f"Survival mode on — seat retune/record skipped. "
                        f"blockers={gates.get('blockers')}."
                    )
                    n = notify(
                        "desk_ram_starved_streams",
                        detail=detail,
                        dedupe_key=f"desk_ram:{want_n}",
                        root=root,
                    )
                    if not n.get("skipped"):
                        _mark_desk_notify_sent(
                            "desk_ram_starved",
                            int(streak_row.get("streak") or 0),
                            root=root,
                        )
                out["steps"].append(
                    {
                        "step": "desk_ram_starved_notify",
                        "ok": bool(n.get("ok")),
                        "skipped": n.get("skipped"),
                        "reason": n.get("reason"),
                        "streak": streak_row.get("streak"),
                        "avail_gb": avail,
                        "want_streams": want_n,
                        "floor_gb": MIN_RAM_GB,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {"step": "desk_ram_starved_notify", "ok": False, "error": str(exc)}
                )
            try:
                from .host_reboot import (
                    hd_player_private_leak,
                    recycle_bluestacks_for_ram,
                    request_windows_reboot,
                    windows_reboot_allowed,
                )

                leak = hd_player_private_leak()
                # Always soft-recycle when starved — leak flag alone missed dual-seat
                # pressure under the desk floor.
                recycled = recycle_bluestacks_for_ram(
                    root=root,
                    why="desk_ram_starved",
                    dry_run=False,
                    relaunch=True,
                    stop_captures=True,
                    force=False,
                )
                out["steps"].append(
                    {
                        "step": "recycle_bluestacks_for_ram",
                        "ok": bool(recycled.get("ok")),
                        "skipped": recycled.get("skipped"),
                        "reason": recycled.get("reason"),
                        "before_avail_gb": recycled.get("before_avail_gb"),
                        "after_avail_gb": recycled.get("after_avail_gb"),
                        "delta_avail_gb": recycled.get("delta_avail_gb"),
                        "leak": leak,
                        "leak_after": recycled.get("leak_after"),
                    }
                )
                try:
                    gates = preflight(root=root, hold_lock=True)
                    out["guard"] = gates
                    if gates.get("ok"):
                        survival_only = False
                        out["survival_only"] = False
                        want_record = True and bool(gates.get("allow_record"))
                        allow_recover = bool(gates.get("allow_recover"))
                        out["want_record"] = want_record
                        out["steps"].append(
                            {
                                "step": "preflight_after_recycle",
                                "ok": True,
                                "blockers": gates.get("blockers"),
                                "want_record": want_record,
                            }
                        )
                    else:
                        out["steps"].append(
                            {
                                "step": "preflight_after_recycle",
                                "ok": False,
                                "blockers": gates.get("blockers"),
                            }
                        )
                except Exception as gexc:  # noqa: BLE001
                    out["steps"].append(
                        {
                            "step": "preflight_after_recycle",
                            "ok": False,
                            "error": str(gexc),
                        }
                    )

                # Soft recycle did not clear survival → full PC reboot (Autologon).
                still_starved = bool(survival_only) or (
                    isinstance(gates, dict) and not gates.get("ok")
                    and any(
                        str(b).startswith("ram_free_gb=")
                        for b in (gates.get("blockers") or [])
                    )
                )
                if still_starved and windows_reboot_allowed(root):
                    try:
                        from .notify import notify as _notify

                        mem2 = (
                            (gates.get("memory") or {})
                            if isinstance(gates, dict)
                            else {}
                        )
                        avail2 = float(
                            mem2.get("avail_gb")
                            or recycled.get("after_avail_gb")
                            or 0
                        )
                        _notify(
                            "desk_ram_windows_reboot",
                            detail=(
                                f"Soft BlueStacks recycle left RAM starved "
                                f"(avail={avail2:.2f}GB < {MIN_RAM_GB}GB). "
                                f"Arming Windows reboot — Autologon should return "
                                f"the farm session."
                            ),
                            dedupe_key="desk_ram_windows_reboot",
                            root=root,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    rebooted = request_windows_reboot(
                        root=root,
                        why="desk_ram_starved_after_soft",
                        dry_run=False,
                        stop_captures=True,
                    )
                    out["steps"].append(
                        {
                            "step": "windows_reboot_for_ram",
                            "ok": bool(rebooted.get("ok")),
                            "skipped": rebooted.get("skipped"),
                            "reason": rebooted.get("reason"),
                            "rebooted": rebooted.get("rebooted"),
                            "delay_s": rebooted.get("delay_s"),
                            "why": rebooted.get("why"),
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {
                        "step": "recycle_bluestacks_for_ram",
                        "ok": False,
                        "error": str(exc),
                    }
                )
        else:
            # Healthy tick clears the RAM-starve email streak.
            try:
                _bump_desk_notify_streak("desk_ram_starved", active=False, root=root)
            except Exception:
                pass

        recording = 0
        board_seats_done = False
        if run_schedule:
            # Consume the board — do NOT rebuild demand here.
            # OHushScheduleBuilder (every 4h / on demand) owns revise.
            # Desk only restamps hold/player_status onto the published plan.
            try:
                from .recording_schedule import publish_recording_schedule

                board = publish_recording_schedule(root, rebuild_plan=False)
                out["steps"].append(
                    {
                        "step": "recording_schedule_publish",
                        "ok": True,
                        "rebuild_plan": False,
                        "source": board.get("source"),
                        "override_active": bool(board.get("override_active")),
                        "booking_active": bool(board.get("booking_active")),
                        "url": (board.get("urls") or {}).get("local"),
                        "assignments": [
                            {
                                "instance_id": a.get("instance_id"),
                                "channel_id": a.get("channel_id"),
                                "action": a.get("action"),
                                "player_status": a.get("player_status"),
                                "triage_need": (a.get("triage") or {}).get("need")
                                if isinstance(a.get("triage"), dict)
                                else a.get("triage_need"),
                            }
                            for a in (board.get("assignments") or [])
                        ],
                    }
                )
                out["recording_schedule"] = {
                    "source": board.get("source"),
                    "assignments": out["steps"][-1].get("assignments"),
                }
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {
                        "step": "recording_schedule_publish",
                        "ok": False,
                        "error": str(exc),
                    }
                )
            # Sports/TNF: sync job.guide ← shortcut + page stale guides before due.
            if allow_recover:
                try:
                    from .live_capture_guards import preflight_sports_jobs

                    pref = preflight_sports_jobs(root=root)
                    out["steps"].append(
                        {
                            "step": "sports_guide_preflight",
                            "ok": bool(pref.get("ok")),
                            "synced": len(pref.get("synced") or []),
                            "stale_pages": len(pref.get("stale_pages") or []),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "sports_guide_preflight", "ok": False, "error": str(exc)}
                    )
            # Materialize plan → jobs + run-due only when tape is owed.
            if allow_recover and want_record:
                try:
                    from .coverage_farm import schedule_from_plan

                    sfp = schedule_from_plan(
                        root,
                        rebuild_plan=False,
                        dry_run=False,
                    )
                    out["steps"].append(
                        {
                            "step": "schedule_from_plan",
                            "ok": bool(sfp.get("ok")),
                            "jobs": len(sfp.get("jobs") or []),
                            "skipped": len(sfp.get("skipped") or []),
                            "schedule_source": sfp.get("schedule_source"),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "schedule_from_plan", "ok": False, "error": str(exc)}
                    )
                if _over_budget():
                    out["steps"].append(
                        {
                            "step": "schedule_run_due",
                            "ok": True,
                            "skipped": True,
                            "reason": "tick_budget",
                        }
                    )
                else:
                    # Cap so instance loop still gets time this tick.
                    due_timeout = min(
                        90.0, max(20.0, deadline - time.time() - 25.0)
                    )
                    due = _run_module(
                        ["schedule", "run-due"], timeout=due_timeout
                    )
                    out["steps"].append(
                        {"step": "schedule_run_due", "ok": due.get("ok")}
                    )
            elif not want_record:
                out["steps"].append(
                    {
                        "step": "schedule_run_due",
                        "ok": True,
                        "skipped": True,
                        "reason": "want_record_false",
                    }
                )

            # --- BOARD FIRST -------------------------------------------------
            # Open+tape the published want before any chore can eat the tick.
            if not want_record:
                out["steps"].append(
                    {
                        "step": "seat_agent",
                        "ok": True,
                        "skipped": True,
                        "reason": "want_record_false",
                        "detail": "label/overnight — hands off Streamers seats",
                    }
                )
                board_seats_done = True
                reconcile_seat = None  # type: ignore[assignment]
            else:
                try:
                    from .seat_agent import reconcile_seat
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "seat_agent_import", "ok": False, "error": str(exc)}
                    )
                    reconcile_seat = None  # type: ignore[assignment]
            if not board_seats_done:
                out["steps"].append(
                    {
                        "step": "board_first",
                        "ok": True,
                        "detail": "seats before unique/heartbeat/todos",
                    }
                )
            for row in enabled_streamers(root):
                if reconcile_seat is None:
                    break
                if _over_budget():
                    out["steps"].append(
                        {
                            "step": "tick_budget_abort",
                            "ok": True,
                            "elapsed_s": round(time.time() - tick_started, 1),
                            "budget_s": tick_budget_s,
                            "detail": "skip remaining seats — desk tick must finish",
                        }
                    )
                    break
                heartbeat_desk_lock(root)
                mid = memory_snapshot()
                if float(mid.get("avail_gb") or 0) < MIN_RAM_GB:
                    try:
                        from .reclaim_capture_ram import execute_reclaim

                        reclaim_cap = execute_reclaim(
                            root=root, aggressive=True, dry_run=False
                        )
                        mid = reclaim_cap.get("after") or memory_snapshot()
                        out["steps"].append(
                            {
                                "step": "abort_ram_pressure",
                                "memory": mid,
                                "reclaim_capture": {
                                    "killed_n": reclaim_cap.get("killed_n"),
                                    "ok": reclaim_cap.get("ok"),
                                },
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        out["steps"].append(
                            {"step": "abort_ram_pressure", "error": str(exc)}
                        )
                    if float((mid or {}).get("avail_gb") or 0) < MIN_RAM_GB and not want_record:
                        break
                if _hd_player_count() > MAX_HD_PLAYERS:
                    out["steps"].append({"step": "abort_hd_player_cap"})
                    break
                iid = str(row["id"])
                do_rec = want_record and recording < max_streams
                seat_out = reconcile_seat(
                    iid,
                    root=root,
                    minutes=minutes,
                    want_record=do_rec,
                    allow_freeze_restart=bool(allow_recover),
                )
                inst_out = {
                    "instance_id": iid,
                    "ok": bool(seat_out.get("ok")),
                    "action": seat_out.get("action"),
                    "want": seat_out.get("want"),
                    "busy": seat_out.get("action")
                    in {"hold", "retuned", "freeze_restarted", "tape_started"},
                    "started": seat_out.get("started"),
                    "steps": seat_out.get("steps") or [],
                    "kind": "seat_agent",
                }
                out["instances"].append(inst_out)
                out["steps"].append(
                    {
                        "step": "seat_agent",
                        "instance_id": iid,
                        "action": seat_out.get("action"),
                        "ok": seat_out.get("ok"),
                        "want": seat_out.get("want"),
                        "reason": seat_out.get("reason"),
                    }
                )
                log_decision(
                    "seat_agent",
                    instance_id=iid,
                    ok=bool(seat_out.get("ok")),
                    detail=str(seat_out.get("action") or ""),
                    extra={
                        "want": seat_out.get("want"),
                        "reason": seat_out.get("reason"),
                    },
                    root=root,
                )
                if inst_out.get("busy") or seat_out.get("action") in {
                    "retuned",
                    "tape_started",
                    "freeze_restarted",
                    "hold",
                }:
                    recording += 1
                if recording >= max_streams and not want_record:
                    break
                time.sleep(1.0)
            board_seats_done = True
            out["board_seats_done"] = True

            # Prove-open only when no live capture on that instance (desk triage owns FS).
            if allow_recover:
                try:
                    from .live_capture_guards import prove_open_upcoming_sports

                    proved = prove_open_upcoming_sports(
                        root=root, execute=True, skip_if_capture_busy=True
                    )
                    out["steps"].append(
                        {
                            "step": "prove_open_sports",
                            "ok": bool(proved.get("ok")),
                            "results": len(proved.get("results") or []),
                            "skipped": proved.get("skipped"),
                        }
                    )
                except TypeError:
                    # Older signature without skip_if_capture_busy.
                    try:
                        from .live_capture_guards import prove_open_upcoming_sports

                        proved = prove_open_upcoming_sports(root=root, execute=False)
                        out["steps"].append(
                            {
                                "step": "prove_open_sports",
                                "ok": True,
                                "dry": True,
                                "note": "execute=False — avoid thrash until signature ships",
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        out["steps"].append(
                            {"step": "prove_open_sports", "ok": False, "error": str(exc)}
                        )
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "prove_open_sports", "ok": False, "error": str(exc)}
                    )
            # Booking must have advancing tape — picture-up is not enough (TNF night).
            try:
                from .live_capture_guards import (
                    check_booking_identity,
                    check_booking_tape,
                    write_live_capture_guard_board,
                )

                tape = check_booking_tape(root=root)
                out["steps"].append(
                    {
                        "step": "booking_tape_watch",
                        "ok": bool(tape.get("ok")),
                        "skipped": tape.get("skipped"),
                        "issues": len(tape.get("issues") or []),
                        "pair": tape.get("pair"),
                    }
                )
                # Hygiene: cloud creds, orphan session procs, mid-take chunk ship, disk.
                try:
                    from .capture_hygiene import hygiene_tick

                    hyg = hygiene_tick(root=root)
                    out["steps"].append(
                        {
                            "step": "capture_hygiene",
                            "ok": bool(hyg.get("ok")),
                            "creds_ok": (hyg.get("creds") or {}).get("ok"),
                            "pending_total": (hyg.get("ship") or {}).get("pending_total"),
                            "disk_free_gb": ((hyg.get("ship") or {}).get("disk") or {}).get(
                                "free_gb"
                            ),
                            "orphans_killed": len((hyg.get("orphans") or {}).get("killed") or []),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "capture_hygiene", "ok": False, "error": str(exc)}
                    )
                # Off-air EPG slate with advancing stills is still a dead take.
                try:
                    from .off_air_gate import check_locks_off_air

                    off = check_locks_off_air(root=root, preempt=True)
                    out["steps"].append(
                        {
                            "step": "off_air_lock_watch",
                            "ok": bool(off.get("ok")),
                            "issues": len(off.get("issues") or []),
                            "preempted": len(off.get("actions") or []),
                        }
                    )
                    _emit_desk_receipt(
                        "off_air_lock_watch",
                        ok=bool(off.get("ok")),
                        detail=f"issues={len(off.get('issues') or [])}",
                        extra={"issues": off.get("issues"), "actions": off.get("actions")},
                        root=root,
                    )
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "off_air_lock_watch", "ok": False, "error": str(exc)}
                    )
                ident = check_booking_identity(root=root)
                out["steps"].append(
                    {
                        "step": "booking_identity_watch",
                        "ok": bool(ident.get("ok")),
                        "skipped": ident.get("skipped"),
                        "issues": len(ident.get("issues") or []),
                    }
                )
                board = write_live_capture_guard_board(root=root)
                out["steps"].append(
                    {
                        "step": "live_capture_guard_board",
                        "ok": bool(board.get("ok")),
                        "path": (board.get("paths") or {}).get("md"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {"step": "booking_tape_watch", "ok": False, "error": str(exc)}
                )
            minute = datetime.now().minute
            # Guide refresh is heavy — skip while any streamers capture lock is live
            # (used to search-open over a recording player).
            if minute in {0, 30} and allow_recover and recover_budget[0] > 0:
                any_live = False
                try:
                    for row in enabled_streamers(root):
                        lk = get_lock("streamers", str(row.get("id") or ""), root)
                        if lk and not str(lk.get("session_id") or "").startswith(
                            "starting_"
                        ):
                            any_live = True
                            break
                except Exception:
                    any_live = True
                if any_live:
                    out["steps"].append(
                        {
                            "step": "guide_refresh",
                            "ok": True,
                            "skipped": True,
                            "reason": "capture_busy",
                        }
                    )
                else:
                    recover_budget[0] -= 1
                    gr = _run_module(
                        ["schedule", "guide-refresh", "--horizon-hours", "96"],
                        timeout=480.0,
                    )
                    out["steps"].append({"step": "guide_refresh", "ok": gr.get("ok")})
            # Guide catalog phonebook: never during day tape. Weekly walk runs
            # only in the overnight label window (see guide_catalog_night above).
            out["steps"].append(
                {
                    "step": "guide_catalog_day",
                    "ok": True,
                    "skipped": True,
                    "reason": "label_window_only",
                    "detail": "02:00–06:00 ET · weekly max",
                }
            )

        # After seats: duplicates may only re-open the board channel (no random local).
        if allow_recover and recover_budget[0] > 0:
            try:
                from .stream_status import enforce_unique_programs

                uniq = enforce_unique_programs(root=root, execute=True)
                retunes = [
                    a
                    for a in (uniq.get("actions") or [])
                    if a.get("action") == "retune"
                ]
                if retunes:
                    recover_budget[0] = max(0, recover_budget[0] - 1)
                out["steps"].append(
                    {
                        "step": "enforce_unique_programs",
                        "ok": bool(uniq.get("ok")),
                        "duplicates_found": uniq.get("duplicates_found"),
                        "actions": uniq.get("actions"),
                    }
                )
                _emit_desk_receipt(
                    "enforce_unique",
                    ok=bool(uniq.get("ok")),
                    detail=f"dups={uniq.get('duplicates_found')}",
                    extra={"actions": uniq.get("actions")},
                    root=root,
                )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {"step": "enforce_unique_programs", "ok": False, "error": str(exc)}
                )

        # Fleet probe only — instance_tick triage owns fixes (scan_and_fix
        # force=True ladder was who's-on-first with the command center).
        if allow_recover and recover_budget[0] > 1 and not _over_budget():
            try:
                from .heartbeat_fix import scan_and_fix

                reserve = max(1, enabled_n)
                # max_fixes=0 → probe receipts only; triage dispatches the fix.
                max_fixes = 0
                hb = scan_and_fix(root=root, max_fixes=max_fixes)
                fixed_n = int(hb.get("fixed") or 0)
                if fixed_n:
                    recover_budget[0] = max(reserve, recover_budget[0] - fixed_n)
                hb_results = [
                    {
                        "instance_id": r.get("instance_id"),
                        "ok": r.get("ok"),
                        "skipped": r.get("skipped"),
                        "reason": r.get("reason")
                        or (r.get("probe") or {}).get("reason"),
                        "steps": [
                            s.get("step")
                            for s in (r.get("steps") or [])
                            if isinstance(s, dict)
                        ][:12],
                    }
                    for r in (hb.get("results") or [])
                ]
                out["steps"].append(
                    {
                        "step": "heartbeat_scan",
                        "ok": bool(hb.get("ok")),
                        "fixed": fixed_n,
                        "results": hb_results,
                    }
                )
                for r in hb_results:
                    log_decision(
                        "heartbeat_scan_result",
                        instance_id=str(r.get("instance_id") or "") or None,
                        ok=bool(r.get("ok")),
                        detail=str(r.get("reason") or ""),
                        extra={"skipped": r.get("skipped"), "fix_steps": r.get("steps")},
                        root=root,
                    )
                _emit_desk_receipt(
                    "heartbeat_scan",
                    ok=bool(hb.get("ok")),
                    detail=f"fixed={fixed_n}",
                    extra={"results": hb_results},
                    root=root,
                )
            except Exception as exc:  # noqa: BLE001
                out["steps"].append(
                    {"step": "heartbeat_scan", "ok": False, "error": str(exc)}
                )

        # Seats already ran board-first (right after schedule publish). Chores
        # above (unique / heartbeat) must not re-open seats here.
        if board_seats_done:
            out["steps"].append(
                {
                    "step": "seat_agent",
                    "ok": True,
                    "skipped": True,
                    "reason": "already_board_first",
                }
            )
        else:
            # Fallback when run_schedule=False skipped the early pass.
            recording = 0
            if not want_record:
                out["steps"].append(
                    {
                        "step": "seat_agent",
                        "ok": True,
                        "skipped": True,
                        "reason": "want_record_false",
                        "detail": "label/overnight — hands off Streamers seats",
                    }
                )
                reconcile_seat = None  # type: ignore[assignment]
            else:
                try:
                    from .seat_agent import reconcile_seat
                except Exception as exc:  # noqa: BLE001
                    out["steps"].append(
                        {"step": "seat_agent_import", "ok": False, "error": str(exc)}
                    )
                    reconcile_seat = None  # type: ignore[assignment]
            for row in enabled_streamers(root):
                if reconcile_seat is None:
                    break
                if _over_budget():
                    out["steps"].append(
                        {
                            "step": "tick_budget_abort",
                            "ok": True,
                            "elapsed_s": round(time.time() - tick_started, 1),
                            "budget_s": tick_budget_s,
                            "detail": "skip remaining seats — desk tick must finish",
                        }
                    )
                    break
                iid = str(row["id"])
                do_rec = want_record and recording < max_streams
                seat_out = reconcile_seat(
                    iid,
                    root=root,
                    minutes=minutes,
                    want_record=do_rec,
                    allow_freeze_restart=bool(allow_recover),
                )
                out["instances"].append(
                    {
                        "instance_id": iid,
                        "ok": bool(seat_out.get("ok")),
                        "action": seat_out.get("action"),
                        "want": seat_out.get("want"),
                        "kind": "seat_agent",
                    }
                )
                out["steps"].append(
                    {
                        "step": "seat_agent",
                        "instance_id": iid,
                        "action": seat_out.get("action"),
                        "ok": seat_out.get("ok"),
                        "want": seat_out.get("want"),
                        "reason": seat_out.get("reason"),
                    }
                )
                if seat_out.get("action") in {
                    "retuned",
                    "tape_started",
                    "freeze_restarted",
                    "hold",
                }:
                    recording += 1
                time.sleep(1.0)

        # Open-model todo AFTER per-instance fixes (same recover pool; don't starve clones).
        try:
            from .open_model_todos import desk_work_once, next_open, reprioritize

            repo = reprioritize(root)
            out["steps"].append(
                {
                    "step": "hush_todos_reprioritize",
                    "ok": repo.get("ok"),
                    "open": repo.get("open"),
                    "fleet_ingested": repo.get("fleet_ingested"),
                    "top": (repo.get("top") or {}).get("todo_key")
                    if isinstance(repo.get("top"), dict)
                    else None,
                }
            )
            if allow_recover and recover_budget[0] > 0 and repo.get("open"):
                worked = desk_work_once(root, owner="desk")
                todo_key = str((worked.get("todo") or {}).get("todo_key") or "")
                todo_iid = None
                try:
                    from .open_model_todos import _todo_instance_id

                    todo_iid = _todo_instance_id(worked.get("todo") or {})
                except Exception:
                    todo_iid = None
                out["steps"].append(
                    {
                        "step": "hush_todo_work",
                        "ok": worked.get("ok"),
                        "todo_key": todo_key,
                        "fix": {
                            k: (worked.get("fix") or {}).get(k)
                            for k in ("resolved", "blocked", "lesson", "ok")
                        },
                    }
                )
                log_decision(
                    "hush_todo_work",
                    instance_id=todo_iid,
                    ok=bool(worked.get("ok")),
                    detail=todo_key,
                    extra={
                        "fix": out["steps"][-1].get("fix"),
                        "fix_steps": [
                            s.get("step")
                            for s in ((worked.get("fix") or {}).get("steps") or [])
                            if isinstance(s, dict)
                        ][:12],
                    },
                    root=root,
                )
                _emit_desk_receipt(
                    "todo_work",
                    ok=bool(worked.get("ok")),
                    detail=todo_key,
                    extra={"fix": out["steps"][-1].get("fix")},
                    root=root,
                )
                if not worked.get("skipped"):
                    recover_budget[0] = max(0, recover_budget[0] - 1)
            out["hush_todo_top"] = next_open(root)
        except Exception as exc:  # noqa: BLE001
            out["steps"].append({"step": "hush_todos", "ok": False, "error": str(exc)})

        out["guard"]["budgets_left"] = {
            "recover": recover_budget[0],
            "vision": vision_budget[0],
            "recording_slots_used": recording,
        }

        # Outcome scoreboard (expected vs live). Watchdog also writes this every 1m.
        try:
            from .tape_watchdog import evaluate_tape_health

            tape = evaluate_tape_health(root=root, max_streams=max_streams)
            out["tape_scoreboard"] = tape
            out["steps"].append(
                {
                    "step": "tape_scoreboard",
                    "ok": int(tape.get("gap") or 0) == 0 or not tape.get("want_record"),
                    "expected": tape.get("expected_sessions"),
                    "live": tape.get("live_sessions"),
                    "gap": tape.get("gap"),
                    "want_record": tape.get("want_record"),
                }
            )
        except Exception as exc:  # noqa: BLE001
            out["steps"].append(
                {"step": "tape_scoreboard", "ok": False, "error": str(exc)}
            )

        out["board"] = str(_write_board(out, sched, max_streams, want_record))
        try:
            write_tick_checklist(out, root=root)
            out["steps"].append(
                {
                    "step": "checklist",
                    "ok": bool((out.get("checklist") or {}).get("ok")),
                    "fails": (out.get("checklist") or {}).get("fails"),
                    "fail_n": (out.get("checklist") or {}).get("fail_n"),
                }
            )
        except Exception as exc:  # noqa: BLE001
            out["steps"].append({"step": "checklist", "ok": False, "error": str(exc)})
        _append(out, root)
        return out
    finally:
        try:
            hb.stop()
        except Exception:
            pass
        release_desk_lock(root)


def _write_board(
    out: dict[str, Any],
    sched: dict[str, Any],
    max_streams: int,
    want_record: bool,
    *,
    note: str = "",
) -> Path:
    root = ensure_data_layout()
    gates = (out.get("guard") or {}).get("preflight") or {}
    lines = [
        "# Desk orchestrator",
        "",
        f"Checked `{out.get('checked_utc')}` · mode **{sched.get('mode')}** · "
        f"max_streams **{max_streams}** · want_record **{want_record}**",
        "",
    ]
    pol = out.get("record_policy") or {}
    if pol:
        lines.append(
            f"Record policy: must_record=**{pol.get('must_record')}** — {pol.get('why')}"
        )
        lines.append("")
    tape = out.get("tape_scoreboard") or {}
    if tape:
        lines.append(
            f"Tape: expected **{tape.get('expected_sessions')}** · "
            f"live **{tape.get('live_sessions')}** · gap **{tape.get('gap')}**"
        )
        lines.append("")
    asg = (out.get("recording_schedule") or {}).get("assignments") or []
    if asg:
        lines.append("Schedule assignments:")
        for a in asg[:4]:
            lines.append(
                f"- `{a.get('instance_id')}` → `{a.get('channel_id')}` "
                f"({a.get('action') or 'hold'})"
            )
        lines.append("")
    if note:
        lines.append(f"**{note}**")
        lines.append("")
    if out.get("skipped"):
        lines.append(f"Skipped: `{out.get('reason')}`")
        lines.append("")
    lines.extend(
        [
            "## Guards",
            f"- Preflight ok: **{gates.get('ok')}** blockers={gates.get('blockers') or []}",
            f"- HD-Players: {gates.get('hd_players')} · other desk pythons: "
            f"{gates.get('other_desk_pythons')} {gates.get('other_desk_pids') or []}",
            f"- Limits: `{json.dumps(gates.get('limits') or {})}`",
            "",
            "| Instance | Action | Kind | Identity health | Reason | Busy |",
            "|---|---|---|---|---|---|",
        ]
    )
    for inst in out.get("instances") or []:
        h = inst.get("health") or {}
        reason = str(h.get("reason") or "—").replace("|", "/")[:48]
        lines.append(
            f"| {inst.get('instance_id')} | {inst.get('action')} | {inst.get('kind')} | "
            f"{h.get('ok')} | {reason} | {inst.get('busy')} |"
        )
    # Show tick control steps (unique / heartbeat / todos) for receipts.
    control = [
        s
        for s in (out.get("steps") or [])
        if s.get("step")
        in {
            "enforce_unique_programs",
            "heartbeat_scan",
            "hush_todos_reprioritize",
            "hush_todo_work",
        }
    ]
    if control:
        lines.extend(["", "## Control steps", ""])
        for s in control:
            lines.append(f"- `{s.get('step')}` ok={s.get('ok')} {json.dumps({k: v for k, v in s.items() if k not in {'step', 'ok', 'actions', 'results', 'fix'} or k == 'fixed'}, default=str)[:180]}")
    lines.extend(
        [
            "",
            "Safety: single-flight lock · Task Scheduler IgnoreNew · RAM/disk/HD caps · "
            "recover/vision budgets · identity gate before ON_AIR · no new take while named lock held.",
            "",
            "Policy todos: `C:\\OHushData\\indexes\\OPEN_MODEL_TODO.md` "
            "(duplicate/wrong/lag + HUSH; desk works wired fixes).",
            "",
            "Receipts: `farm_run` events `desk_*` + `STREAM_STATUS.md` root_cause.",
            "Decisions: `indexes/desk_decisions.jsonl` (intended channel vs what recover opened).",
            "",
            "Schedule board: http://127.0.0.1:3020/schedule · https://ohush.co/schedule",
            "Overwrite: `python -m tools.windows_lab recording_schedule set-override --why … --assign Nougat32:FOX_NEWS_US`",
            "Cron: `python -m tools.windows_lab desk install-task --register --minutes 1`",
            "",
        ]
    )
    top = out.get("hush_todo_top")
    if top:
        lines.insert(
            3,
            f"HUSH top todo: `{top.get('todo_key')}` p={top.get('priority')} — "
            f"{(top.get('detail') or '')[:100]}",
        )
        lines.insert(4, "")
    path = board_path(root)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def install_task(
    *,
    minutes: int = 1,
    register: bool = False,
    repo: Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    repo = repo or _repo_root()
    root = ensure_data_layout(root)
    farm = root / "farm"
    farm.mkdir(parents=True, exist_ok=True)
    (root / "work" / "logs").mkdir(parents=True, exist_ok=True)
    py = _python()
    wrapper = farm / "run_desk_orchestrator.cmd"
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f"set OHUSH_DATA_ROOT={root}",
                f"set OHUSH_VISION=1",
                f"cd /d {repo}",
                f'"{py}" -m tools.windows_lab desk tick >> "{root}\\work\\logs\\desk_orchestrator.log" 2>&1',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    hidden = farm / "run_desk_hidden.vbs"
    hidden.write_text(
        "\r\n".join(
            [
                "' Hidden launcher - no console flash",
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.Run "cmd /c ""{wrapper}""", 0, True',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    ps1 = farm / "register_desk_orchestrator.ps1"
    ps1.write_text(
        f"""# OHush desk orchestrator (frame-watch + recover + record)
$ErrorActionPreference = "Stop"
$taskName = "OHushDeskOrchestrator"
$hidden = {json.dumps(str(hidden))}
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$hidden`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {int(minutes)}) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew -Hidden
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Output "Registered $taskName every {int(minutes)} min (hidden via $hidden)"
""",
        encoding="utf-8",
    )
    registered = None
    if register:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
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

    p = argparse.ArgumentParser(description="Desk orchestrator cron")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="One full desk pass (single-flight)")
    t.add_argument("--max-streams", type=int, default=None)
    t.add_argument("--minutes", type=float, default=DEFAULT_MINUTES)
    t.add_argument("--no-schedule", action="store_true")
    i = sub.add_parser("install-task", help="Register Task Scheduler job")
    i.add_argument("--minutes", type=int, default=1)
    i.add_argument("--register", action="store_true")
    sub.add_parser("board", help="Print DESK.md path / last state hint")
    sub.add_parser("preflight", help="Show resource/overlap gates only")

    args = p.parse_args(argv)
    if args.cmd == "tick":
        report = tick(
            max_streams=args.max_streams,
            minutes=args.minutes,
            run_schedule=not args.no_schedule,
        )
        print(json.dumps(report, indent=2, default=str))
        return 0 if report.get("ok") else 2
    if args.cmd == "install-task":
        report = install_task(minutes=args.minutes, register=args.register)
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") and (
            not report.get("registered") or report["registered"].get("returncode", 0) == 0
        ) else 2
    if args.cmd == "board":
        path = board_path()
        print(json.dumps({"board": str(path), "exists": path.is_file()}, indent=2))
        return 0
    if args.cmd == "preflight":
        gates = preflight()
        print(json.dumps(gates, indent=2))
        return 0 if gates.get("ok") else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
