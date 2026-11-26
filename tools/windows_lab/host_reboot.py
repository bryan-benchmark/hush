"""Host RAM survival — daily soft recycle + sustained low-RAM reclaim.

Default is **soft** (no Windows reboot / no sign-in):
  • Kill hung watchdog ticks, reclaim pipeline leases
  • Hard-stop excess / disabled HD-Players; recycle enabled engines if still low
  • Daily recycle **after** the Lab label window (default ~06:10 ET)

Optional Windows host reboot when enable flag sets
``\"windows_reboot\": true``. Prefer Autologon (Sysinternals) so the farm
comes back without a manual sign-in; otherwise reboot leaves the desk locked.

Rules:
  • Emergency: free RAM under floor for ~10 continuous minutes → soft reclaim
  • Never act while Lab is labeling — finish pass, wait settle, then act
  • Never fire the daily reboot inside the label window (even if label idle)
  • Cap: cooldown between heavy recycles (default 6h)
  • Booth / owner-hold skips

State: ``farm/host_reboot_state.json``
Enable: ``farm/host_reboot_enabled.json``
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
from zoneinfo import ZoneInfo

from .config import ensure_data_layout, farm_dir

ET = ZoneInfo("America/New_York")
STATE_NAME = "host_reboot_state.json"
ENABLE_NAME = "host_reboot_enabled.json"
AUDIT_NAME = "host_reboot_audit.jsonl"

# Daily reboot window (ET local clock) — AFTER label end (default 06:00→06:10).
# Old 05:50 fired inside 02:00–06:00 and cut nights where label never spawned.
DAILY_HOUR = int(os.environ.get("OHUSH_HOST_REBOOT_HOUR") or 6)
DAILY_MINUTE = int(os.environ.get("OHUSH_HOST_REBOOT_MINUTE") or 10)
DAILY_WINDOW_MIN = int(os.environ.get("OHUSH_HOST_REBOOT_WINDOW_MIN") or 15)

# Emergency RAM path — tighter than desk record floor (6 GB).
RAM_FLOOR_GB = float(os.environ.get("OHUSH_HOST_REBOOT_RAM_GB") or 1.5)
RAM_STREAK_MIN = float(os.environ.get("OHUSH_HOST_REBOOT_RAM_MIN") or 10.0)

# After labeling lock clears, wait before reboot.
LABEL_SETTLE_MIN = float(os.environ.get("OHUSH_HOST_REBOOT_LABEL_SETTLE_MIN") or 5.0)

# Do not reboot twice inside this window.
COOLDOWN_H = float(os.environ.get("OHUSH_HOST_REBOOT_COOLDOWN_H") or 6.0)

SHUTDOWN_DELAY_S = int(os.environ.get("OHUSH_HOST_REBOOT_DELAY_S") or 60)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _state_path(root: Path) -> Path:
    return farm_dir(root) / STATE_NAME


def _enable_path(root: Path) -> Path:
    return farm_dir(root) / ENABLE_NAME


def _audit_path(root: Path) -> Path:
    return farm_dir(root) / AUDIT_NAME


def _load_state(root: Path) -> dict[str, Any]:
    path = _state_path(root)
    if not path.is_file():
        return {}
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return row if isinstance(row, dict) else {}


def _save_state(row: dict[str, Any], root: Path) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")


def _audit(event: str, *, root: Path, **extra: Any) -> None:
    path = _audit_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"utc": _now_iso(), "event": event, **extra}, default=str)
            + "\n"
        )


def enable_config(root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    path = _enable_path(root)
    if not path.is_file():
        return {"enabled": False, "windows_reboot": False}
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"enabled": False, "windows_reboot": False}
    if not isinstance(row, dict):
        return {"enabled": False, "windows_reboot": False}
    return row


def is_enabled(root: Path | None = None) -> bool:
    root = ensure_data_layout(root)
    if str(os.environ.get("OHUSH_HOST_REBOOT_ENABLE") or "").strip() in {
        "1",
        "true",
        "yes",
    }:
        return True
    return bool(enable_config(root).get("enabled"))


def windows_reboot_allowed(root: Path | None = None) -> bool:
    """Full PC reboot — off unless explicitly opted in (pair with Autologon)."""
    if str(os.environ.get("OHUSH_HOST_REBOOT_WINDOWS") or "").strip() in {
        "1",
        "true",
        "yes",
    }:
        return True
    return bool(enable_config(root).get("windows_reboot"))


def request_windows_reboot(
    *,
    root: Path | None = None,
    why: str = "ram_low",
    dry_run: bool = False,
    stop_captures: bool = True,
) -> dict[str, Any]:
    """Stop captures (optional) and arm ``shutdown /r`` when windows_reboot is on.

    No-ops with ``skipped`` when Windows reboot is not enabled or cooldown blocks.
    """
    root = ensure_data_layout(root)
    out: dict[str, Any] = {
        "ok": True,
        "why": why,
        "windows_reboot_allowed": windows_reboot_allowed(root),
        "enabled": is_enabled(root),
    }
    if not windows_reboot_allowed(root):
        out["ok"] = False
        out["skipped"] = True
        out["reason"] = "windows_reboot_disabled"
        return out
    if not is_enabled(root):
        out["ok"] = False
        out["skipped"] = True
        out["reason"] = "host_reboot_disabled"
        return out
    # Windows reboot cooldown is independent of soft BlueStacks recycle so desk
    # can escalate soft→Windows in the same survival tick.
    cool_ok, cool_age_h = _cooldown_ok(_load_state(root), key="last_reboot_utc")
    out["cooldown_ok"] = cool_ok
    out["hours_since_windows_reboot"] = cool_age_h
    if not cool_ok:
        out["ok"] = False
        out["skipped"] = True
        out["reason"] = "cooldown"
        return out
    if stop_captures:
        stopped: list[dict[str, Any]] = []
        try:
            from .farm_ops import stop_job_capture
            from .instances import list_instances
            from .locks import get_lock

            for row in list_instances(root) or []:
                iid = str((row or {}).get("id") or "")
                if not iid:
                    continue
                lock = get_lock("streamers", iid, root=root)
                if not lock:
                    continue
                stopped.append(
                    stop_job_capture(
                        {
                            "session_id": lock.get("session_id"),
                            "instance_id": iid,
                            "pid": lock.get("holder_pid"),
                        },
                        root=root,
                        reason=f"windows_reboot:{why}",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            stopped.append({"ok": False, "error": str(exc)})
        out["stopped_captures"] = stopped
    # Desk must not wake from Autologon with two overlapping ticks + stale lock.
    try:
        from .desk_orchestrator import desk_lock_path, kill_other_desk_ticks

        culled = kill_other_desk_ticks(keep_pid=-1, why=f"windows_reboot:{why}")
        out["desk_ticks_culled"] = culled
        lp = desk_lock_path(root)
        if lp.is_file():
            lp.unlink(missing_ok=True)
            out["desk_lock_cleared"] = True
    except Exception as exc:  # noqa: BLE001
        out["desk_pre_reboot_cleanup"] = {"ok": False, "error": str(exc)}
    fired = _execute_reboot(root=root, why=why, dry_run=bool(dry_run))
    out.update(fired)
    return out


def set_enabled(
    enabled: bool = True,
    *,
    root: Path | None = None,
    why: str = "",
    windows_reboot: bool = False,
) -> dict[str, Any]:
    root = ensure_data_layout(root)
    path = _enable_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = enable_config(root)
    row = {
        "enabled": bool(enabled),
        # Default soft — Windows reboot requires explicit true (sign-in pain).
        "windows_reboot": bool(windows_reboot)
        if windows_reboot or "windows_reboot" not in prev
        else bool(prev.get("windows_reboot")),
        "why": (why or ("install" if enabled else "disabled"))[:200],
        "updated_utc": _now_iso(),
    }
    if not enabled:
        row["windows_reboot"] = False
    # When enabling without asking for windows reboot, force soft-only.
    if enabled and not windows_reboot:
        row["windows_reboot"] = False
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    _audit("enable" if enabled else "disable", root=root, **row)
    return {"ok": True, "path": str(path), **row}


def labeling_busy(root: Path | None = None) -> dict[str, Any]:
    """True while a live Lab label pass holds the single-flight lock."""
    root = ensure_data_layout(root)
    try:
        from .farm_label_lock import status as label_status

        st = label_status(root) or {}
    except Exception as exc:  # noqa: BLE001
        return {"busy": False, "error": str(exc)}
    held = bool(st.get("held")) and not bool(st.get("stale"))
    return {
        "busy": held,
        "held": bool(st.get("held")),
        "stale": bool(st.get("stale")),
        "pid": st.get("pid"),
        "phase": st.get("phase"),
        "age_s": st.get("age_s"),
        "beat_age_s": st.get("beat_age_s"),
    }


def daily_reboot_clock(root: Path | None = None) -> tuple[int, int]:
    """Hour/minute ET for the daily recycle — after label window by default."""
    if os.environ.get("OHUSH_HOST_REBOOT_HOUR") or os.environ.get(
        "OHUSH_HOST_REBOOT_MINUTE"
    ):
        return DAILY_HOUR, DAILY_MINUTE
    try:
        from .fleet_daypart import label_window_hours

        _start, end_h = label_window_hours(root)
        # Ten minutes after label end so overnight can finish the last tick.
        total_min = int(end_h) * 60 + 10
        return (total_min // 60) % 24, total_min % 60
    except Exception:
        return DAILY_HOUR, DAILY_MINUTE


def in_daily_window(
    now_et: datetime | None = None, *, root: Path | None = None
) -> bool:
    local = now_et or datetime.now(ET)
    hour, minute = daily_reboot_clock(root)
    start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    end_min = minute + DAILY_WINDOW_MIN
    end = start.replace(
        hour=hour + (end_min // 60),
        minute=end_min % 60,
    )
    return start <= local < end


def in_label_schedule_window(
    now_et: datetime | None = None, *, root: Path | None = None
) -> bool:
    """True inside daypart label hours — daily reboot must not fire here."""
    try:
        from .fleet_daypart import in_label_window

        return bool(in_label_window(now_et or datetime.now(ET), root=root))
    except Exception:
        local = now_et or datetime.now(ET)
        return 2 <= int(local.hour) < 6


def free_ram_gb() -> float | None:
    try:
        from .desk_orchestrator import memory_snapshot

        mem = memory_snapshot() or {}
        return float(mem.get("avail_gb") or 0) or None
    except Exception:
        try:
            import psutil

            return round(psutil.virtual_memory().available / (1024**3), 2)
        except Exception:
            return None


def _cooldown_ok(
    state: dict[str, Any], *, key: str = "last_reboot_utc"
) -> tuple[bool, float]:
    """True when enough hours since last heavy action (Windows or soft)."""
    last = str(state.get(key) or "")
    if not last and key == "last_soft_recycle_utc":
        # Legacy: soft used to stamp last_reboot_utc only.
        last = str(state.get("last_reboot_utc") or "")
    if not last:
        return True, 0.0
    try:
        dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_h = (_now_utc() - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    except ValueError:
        return True, 0.0
    return age_h >= COOLDOWN_H, round(age_h, 2)


def _soft_reclaim_ram(*, root: Path, recycle_engines: bool = False) -> dict[str, Any]:
    """Free RAM without Windows reboot: hung ticks, leases, excess HD-Players."""
    actions: list[dict[str, Any]] = []
    try:
        import psutil

        me = os.getpid()
        for p in psutil.process_iter(["pid", "cmdline", "create_time"]):
            if int(p.info.get("pid") or 0) == me:
                continue
            try:
                cmd = " ".join(p.info.get("cmdline") or [])
            except Exception:
                continue
            if "tools.windows_lab.tape_watchdog" in cmd and "tick" in cmd:
                age = time.time() - float(p.info.get("create_time") or time.time())
                if age >= 180:
                    try:
                        psutil.Process(int(p.info["pid"])).terminate()
                        actions.append(
                            {"kill_watchdog": p.info["pid"], "age_s": round(age, 1)}
                        )
                    except Exception as exc:  # noqa: BLE001
                        actions.append({"kill_watchdog_err": str(exc)})
    except Exception as exc:  # noqa: BLE001
        actions.append({"psutil_err": str(exc)})
    try:
        from .instances import list_instances, list_running_engines, stop_bluestacks
        from .pipeline_lease import reclaim_hung_lease

        running = set(list_running_engines() or [])
        rows = list(list_instances(root) or [])
        for row in rows:
            iid = str((row or {}).get("id") or "")
            if not iid:
                continue
            out = reclaim_hung_lease(iid, root=root, max_age_s=120.0)
            if out.get("reclaimed"):
                actions.append(
                    {
                        "lease_reclaim": iid,
                        **{k: out.get(k) for k in ("age_s", "purpose")},
                    }
                )
            engine = str((row or {}).get("engine") or iid)
            enabled = bool((row or {}).get("enabled", True))
            # Park disabled-but-running clones (big RAM freeloaders).
            if (not enabled) and (engine in running or iid in running):
                st = stop_bluestacks(iid, root=root, hard=True)
                actions.append(
                    {
                        "stop_disabled": iid,
                        "ok": bool(st.get("ok")),
                        "method": st.get("method"),
                    }
                )
        if recycle_engines:
            # Hard recycle enabled engines still running — frees HD-Player RSS
            # without logging the Windows user out.
            for row in rows:
                iid = str((row or {}).get("id") or "")
                if not iid or not bool((row or {}).get("enabled", True)):
                    continue
                engine = str((row or {}).get("engine") or iid)
                if engine not in running and iid not in running:
                    continue
                st = stop_bluestacks(iid, root=root, hard=True)
                actions.append(
                    {
                        "recycle_stop": iid,
                        "ok": bool(st.get("ok")),
                        "method": st.get("method"),
                    }
                )
    except Exception as exc:  # noqa: BLE001
        actions.append({"engine_err": str(exc)})
    return {"ok": True, "actions": actions, "avail_gb_after": free_ram_gb()}


def hd_player_private_leak(*, min_private_gb: float = 8.0) -> dict[str, Any]:
    """True when HD-Player private bytes look leaked (WS can still look small)."""
    rows: list[dict[str, Any]] = []
    try:
        import psutil

        for p in psutil.process_iter(["pid", "name"]):
            name = str((p.info.get("name") or "")).lower()
            if "hd-player" not in name:
                continue
            try:
                proc = psutil.Process(int(p.info.get("pid") or 0))
                try:
                    full = proc.memory_full_info()
                    priv = float(getattr(full, "private", 0) or 0) / (1024**3)
                except Exception:
                    priv = float(proc.memory_info().vms or 0) / (1024**3)
                rss = float(proc.memory_info().rss or 0) / (1024**3)
            except Exception:
                continue
            rows.append(
                {
                    "pid": int(p.info.get("pid") or 0),
                    "private_gb": round(priv, 2),
                    "rss_gb": round(rss, 2),
                    "leaked": priv >= float(min_private_gb),
                }
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "leaked": False, "players": []}
    leaked = any(r.get("leaked") for r in rows)
    return {
        "ok": True,
        "leaked": leaked,
        "players": rows,
        "private_gb_total": round(sum(float(r.get("private_gb") or 0) for r in rows), 2),
        "min_private_gb": float(min_private_gb),
    }


def _named_process_alive(stems: tuple[str, ...]) -> bool:
    want = {s.lower().removesuffix(".exe") for s in stems}
    try:
        import psutil

        for p in psutil.process_iter(["name"]):
            stem = str(p.info.get("name") or "").lower().removesuffix(".exe")
            if stem in want:
                return True
    except Exception:
        return False
    return False


def _kill_named_processes(stems: tuple[str, ...]) -> dict[str, Any]:
    """Force-kill processes whose exe stem matches (case-insensitive)."""
    want = {s.lower().removesuffix(".exe") for s in stems}
    killed: list[dict[str, Any]] = []
    try:
        import psutil

        for p in psutil.process_iter(["pid", "name"]):
            name = str(p.info.get("name") or "")
            stem = name.lower().removesuffix(".exe")
            if stem not in want:
                continue
            pid = int(p.info.get("pid") or 0)
            try:
                psutil.Process(pid).kill()
                killed.append({"pid": pid, "name": name, "ok": True})
            except Exception as exc:  # noqa: BLE001
                killed.append({"pid": pid, "name": name, "ok": False, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "killed": killed}
    return {"ok": True, "killed": killed, "killed_n": sum(1 for k in killed if k.get("ok"))}


def _kill_bluestacks_helpers() -> dict[str, Any]:
    """Kill BlueStacks helper processes that survive instance poweroff.

    Leaves BstkSVC alone — ``_restart_bstksvc`` owns that process.
    """
    killed: list[dict[str, Any]] = []
    stems = {"hd-adb", "hd-agent", "hd-multiinstance"}
    try:
        import psutil

        for p in psutil.process_iter(["pid", "name"]):
            name = str(p.info.get("name") or "")
            stem = name.lower().removesuffix(".exe")
            if stem not in stems and "appplayerweb" not in stem:
                continue
            pid = int(p.info.get("pid") or 0)
            try:
                psutil.Process(pid).kill()
                killed.append({"pid": pid, "name": name, "ok": True})
            except Exception as exc:  # noqa: BLE001
                killed.append({"pid": pid, "name": name, "ok": False, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "killed": killed}
    return {"ok": True, "killed": killed, "killed_n": sum(1 for k in killed if k.get("ok"))}


def _restart_bstksvc() -> dict[str, Any]:
    """Kill + relaunch BstkSVC.exe (COM host — not a Windows service)."""
    if os.name != "nt":
        return {"ok": False, "skipped": True, "reason": "not_windows"}
    exe = Path(r"C:\Program Files\BlueStacks_nxt\BstkSVC.exe")
    try:
        killed = _kill_named_processes(("bstksvc",))
        for _ in range(10):
            if not _named_process_alive(("bstksvc",)):
                break
            time.sleep(0.4)
        time.sleep(0.8)
        started = None
        if exe.is_file():
            # BlueStacks normally starts this with -Embedding; bare launch is ok —
            # HD-Player will attach / respawn if needed.
            proc = subprocess.Popen(
                [str(exe), "-Embedding"],
                cwd=str(exe.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            started = {"pid": proc.pid, "cmd": [str(exe), "-Embedding"]}
        time.sleep(0.5)
        import psutil

        alive_pids = [
            int(p.info["pid"])
            for p in psutil.process_iter(["pid", "name"])
            if str(p.info.get("name") or "").lower().removesuffix(".exe") == "bstksvc"
        ]
        return {
            "ok": bool(alive_pids or started),
            "killed": killed,
            "started": started,
            "alive_pids": alive_pids,
            "mode": "process",
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "mode": "process"}


def _trim_working_sets(names: tuple[str, ...] | None = None) -> dict[str, Any]:
    """EmptyWorkingSet on fat processes — soft reboot of resident pages."""
    names = names or (
        "Memory Compression",
        "MsMpEng.exe",
        "MsMpEng",
        "HD-Player.exe",
        "HD-Player",
        "BlueStacksAppplayerWeb.exe",
        "BlueStacksAppplayerWeb",
    )
    want = {n.lower().removesuffix(".exe") for n in names}
    want.add("memory compression")
    trimmed: list[dict[str, Any]] = []
    try:
        import ctypes
        import psutil

        k32 = ctypes.windll.kernel32
        for p in psutil.process_iter(["pid", "name"]):
            name = str(p.info.get("name") or "")
            stem = name.lower().removesuffix(".exe")
            if stem not in want and name != "Memory Compression":
                continue
            pid = int(p.info.get("pid") or 0)
            handle = k32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS best-effort
            if not handle:
                handle = k32.OpenProcess(0x0100 | 0x0400, False, pid)  # SET_QUOTA | QUERY
            if not handle:
                trimmed.append({"pid": pid, "name": name, "ok": False, "error": "open_failed"})
                continue
            try:
                ok = bool(ctypes.windll.psapi.EmptyWorkingSet(handle))
                trimmed.append({"pid": pid, "name": name, "ok": ok})
            finally:
                k32.CloseHandle(handle)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "trimmed": trimmed}
    return {
        "ok": True,
        "trimmed": trimmed,
        "trimmed_n": sum(1 for t in trimmed if t.get("ok")),
    }


def recycle_bluestacks_for_ram(
    *,
    root: Path | None = None,
    why: str = "hd_player_private_leak",
    dry_run: bool = False,
    relaunch: bool = True,
    stop_captures: bool = True,
    force: bool = False,
    stagger_relaunch: bool = True,
    fuller_stack: bool = True,
) -> dict[str, Any]:
    """Stop captures, hard-recycle HD-Players (+ helpers), optionally relaunch.

    No Windows reboot. Fuller path also kills AppplayerWeb, restarts BstkSVC,
    trims working sets, and staggers dual relaunch so free RAM can settle.
    """
    root = ensure_data_layout(root)
    before = free_ram_gb()
    leak = hd_player_private_leak()
    cool_ok, cool_age_h = _cooldown_ok(
        _load_state(root), key="last_soft_recycle_utc"
    )
    out: dict[str, Any] = {
        "ok": True,
        "why": why,
        "dry_run": bool(dry_run),
        "before_avail_gb": before,
        "leak": leak,
        "cooldown_ok": cool_ok,
        "hours_since_recycle": cool_age_h,
        "fuller_stack": bool(fuller_stack),
        "stagger_relaunch": bool(stagger_relaunch),
    }
    if not force and not cool_ok:
        out["ok"] = False
        out["skipped"] = True
        out["reason"] = "cooldown"
        return out
    if dry_run:
        out["would"] = [
            "stop_captures",
            "recycle_engines",
            "kill_helpers",
            "restart_bstksvc",
            "trim_working_sets",
            "stagger_relaunch" if relaunch and stagger_relaunch else ("relaunch" if relaunch else None),
        ]
        _audit("recycle_bluestacks_dry_run", root=root, **out)
        return out

    stopped_caps: list[dict[str, Any]] = []
    if stop_captures:
        try:
            from .farm_ops import stop_job_capture
            from .instances import list_instances
            from .locks import get_lock

            for row in list_instances(root) or []:
                iid = str((row or {}).get("id") or "")
                if not iid:
                    continue
                lock = get_lock("streamers", iid, root=root)
                if not lock:
                    continue
                stopped_caps.append(
                    stop_job_capture(
                        {
                            "session_id": lock.get("session_id"),
                            "instance_id": iid,
                            "pid": lock.get("holder_pid"),
                        },
                        root=root,
                        reason=f"recycle_bluestacks:{why}",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            stopped_caps.append({"ok": False, "error": str(exc)})
    out["stopped_captures"] = stopped_caps

    soft = _soft_reclaim_ram(root=root, recycle_engines=True)
    out["soft"] = soft
    out["avail_after_engine_stop"] = free_ram_gb()

    # Poweroff can report ok while HD-Player.exe lingers — force-kill leftovers
    # so relaunch always starts clean (avoids already_running skip).
    out["hd_player_force_kill"] = _kill_named_processes(("hd-player",))
    for _ in range(20):
        if not _named_process_alive(("hd-player",)):
            break
        time.sleep(0.5)
    out["avail_after_hd_kill"] = free_ram_gb()

    if fuller_stack:
        helpers = _kill_bluestacks_helpers()
        out["helpers"] = helpers
        svc = _restart_bstksvc()
        out["bstksvc"] = svc
        time.sleep(2.0)
        # Only trim non-player fat procs here — players are gone until relaunch.
        out["trim"] = _trim_working_sets(("Memory Compression", "MsMpEng.exe", "MsMpEng"))
        out["avail_after_helpers"] = free_ram_gb()

    relaunched: list[dict[str, Any]] = []
    if relaunch:
        try:
            from .instances import get_instance, launch_bluestacks, list_instances

            enabled = [
                str((row or {}).get("id") or "")
                for row in (list_instances(root) or [])
                if bool((row or {}).get("enabled", True)) and str((row or {}).get("id") or "")
            ]
            for i, iid in enumerate(enabled):
                try:
                    # Stagger: wait for free RAM to settle before 2nd player.
                    if stagger_relaunch and i > 0:
                        for _ in range(12):
                            avail_now = free_ram_gb()
                            if avail_now is not None and float(avail_now) >= 6.0:
                                break
                            time.sleep(2.5)
                        settle = free_ram_gb()
                    else:
                        settle = free_ram_gb()
                    inst = get_instance(iid, root=root)
                    launched = launch_bluestacks(inst, launch_app=True)
                    relaunched.append(
                        {
                            "instance_id": iid,
                            "avail_before_launch_gb": settle,
                            **launched,
                        }
                    )
                    time.sleep(5.0 if stagger_relaunch else 2.0)
                except Exception as exc:  # noqa: BLE001
                    relaunched.append({"instance_id": iid, "ok": False, "error": str(exc)})
            time.sleep(2.0)
            if fuller_stack:
                # AppplayerWeb respawns with HD-Player; farm doesn't need it.
                out["helpers_after_relaunch"] = _kill_bluestacks_helpers()
                time.sleep(1.0)
                # Push HD-Player pages out of working set → bumps Available.
                out["trim_after_relaunch"] = _trim_working_sets(
                    ("HD-Player.exe", "HD-Player", "BlueStacksAppplayerWeb.exe")
                )
                time.sleep(1.5)
        except Exception as exc:  # noqa: BLE001
            relaunched.append({"ok": False, "error": str(exc)})
    out["relaunched"] = relaunched

    after = free_ram_gb()
    out["after_avail_gb"] = after
    out["delta_avail_gb"] = (
        round(float(after) - float(before), 2)
        if after is not None and before is not None
        else None
    )
    out["leak_after"] = hd_player_private_leak()
    out["soft_recycled"] = True
    out["rebooted"] = False

    state = _load_state(root)
    state["last_soft_recycle_utc"] = _now_iso()
    state["last_soft_recycle_why"] = why
    # Do not stamp last_reboot_utc — that gates Windows reboot escalation.
    state.pop("pending", None)
    state.pop("label_clear_unix", None)
    state["ram_low_since_unix"] = None
    _save_state(state, root)
    _audit("recycle_bluestacks_for_ram", root=root, **{k: out.get(k) for k in (
        "why", "before_avail_gb", "after_avail_gb", "delta_avail_gb", "soft_recycled",
        "avail_after_engine_stop", "avail_after_helpers",
    )})
    return out


def _execute_soft_recycle(*, root: Path, why: str, dry_run: bool) -> dict[str, Any]:
    """Soft path: reclaim + recycle BlueStacks — no Windows reboot / no sign-in."""
    if dry_run or not is_enabled(root):
        _audit("soft_recycle_dry_run", root=root, why=why, enabled=is_enabled(root))
        return {
            "ok": True,
            "rebooted": False,
            "soft_recycled": False,
            "dry_run": True,
            "why": why,
            "mode": "soft",
        }
    # Prefer full capture-stop + relaunch path (desk autonomy).
    recycled = recycle_bluestacks_for_ram(
        root=root, why=why, dry_run=False, relaunch=True, stop_captures=True, force=True
    )
    return {
        "ok": bool(recycled.get("ok")),
        "rebooted": False,
        "soft_recycled": True,
        "dry_run": False,
        "why": why,
        "mode": "soft",
        "soft": recycled.get("soft"),
        "avail_gb": recycled.get("after_avail_gb"),
        "recycle": recycled,
    }


def _execute_reboot(*, root: Path, why: str, dry_run: bool) -> dict[str, Any]:
    """Prefer soft recycle. Windows reboot only if windows_reboot_allowed()."""
    if not windows_reboot_allowed(root):
        return _execute_soft_recycle(root=root, why=why, dry_run=dry_run)

    msg = f"OHush host reboot: {why}"[:512]
    if dry_run or not is_enabled(root):
        _audit(
            "reboot_dry_run",
            root=root,
            why=why,
            enabled=is_enabled(root),
            delay_s=SHUTDOWN_DELAY_S,
        )
        return {
            "ok": True,
            "rebooted": False,
            "dry_run": True,
            "why": why,
            "delay_s": SHUTDOWN_DELAY_S,
            "mode": "windows",
        }
    if os.name != "nt":
        return {"ok": False, "error": "reboot_windows_only", "why": why}
    cmd = [
        "shutdown",
        "/r",
        "/t",
        str(max(15, SHUTDOWN_DELAY_S)),
        "/c",
        msg,
        "/f",
        "/d",
        "p:4:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except Exception as exc:  # noqa: BLE001
        _audit("reboot_failed", root=root, why=why, error=str(exc))
        return {"ok": False, "error": str(exc), "why": why}
    state = _load_state(root)
    state["last_reboot_utc"] = _now_iso()
    state["last_reboot_why"] = why
    state.pop("pending", None)
    state.pop("label_clear_unix", None)
    state["ram_low_since_unix"] = None
    _save_state(state, root)
    _audit(
        "reboot_armed",
        root=root,
        why=why,
        returncode=proc.returncode,
        stdout=(proc.stdout or "").strip()[:200],
        stderr=(proc.stderr or "").strip()[:200],
        delay_s=SHUTDOWN_DELAY_S,
    )
    return {
        "ok": proc.returncode == 0,
        "rebooted": proc.returncode == 0,
        "dry_run": False,
        "why": why,
        "delay_s": SHUTDOWN_DELAY_S,
        "returncode": proc.returncode,
        "mode": "windows",
        "stderr": (proc.stderr or "").strip()[:200] or None,
    }


def _defer_for_label(
    state: dict[str, Any],
    *,
    root: Path,
    why: str,
    label: dict[str, Any],
) -> dict[str, Any]:
    pending = dict(state.get("pending") or {})
    pending.update(
        {
            "why": why,
            "set_utc": pending.get("set_utc") or _now_iso(),
            "defer": "labeling",
            "label_pid": label.get("pid"),
            "label_phase": label.get("phase"),
        }
    )
    state["pending"] = pending
    state.pop("label_clear_unix", None)
    _save_state(state, root)
    _audit("deferred_labeling", root=root, why=why, label=label)
    return {
        "ok": True,
        "action": "deferred_labeling",
        "why": why,
        "label": label,
        "pending": pending,
    }


def _maybe_fire_pending(
    state: dict[str, Any],
    *,
    root: Path,
    dry_run: bool,
) -> dict[str, Any] | None:
    pending = state.get("pending")
    if not isinstance(pending, dict) or not pending.get("why"):
        return None
    label = labeling_busy(root)
    if label.get("busy"):
        state.pop("label_clear_unix", None)
        _save_state(state, root)
        return {
            "ok": True,
            "action": "waiting_label_finish",
            "pending": pending,
            "label": label,
        }
    # Labeling just cleared — start settle clock.
    clear_u = state.get("label_clear_unix")
    if not clear_u:
        state["label_clear_unix"] = time.time()
        _save_state(state, root)
        _audit("label_cleared_settle_start", root=root, why=pending.get("why"))
        return {
            "ok": True,
            "action": "label_settle",
            "settle_min": LABEL_SETTLE_MIN,
            "pending": pending,
        }
    waited = time.time() - float(clear_u)
    if waited < LABEL_SETTLE_MIN * 60.0:
        return {
            "ok": True,
            "action": "label_settle",
            "waited_s": round(waited, 1),
            "need_s": LABEL_SETTLE_MIN * 60.0,
            "pending": pending,
        }
    why = str(pending.get("why") or "pending")
    return _execute_reboot(root=root, why=f"pending_after_label:{why}", dry_run=dry_run)


def tick(
    *,
    root: Path | None = None,
    dry_run: bool = False,
    force_why: str | None = None,
) -> dict[str, Any]:
    """One-minute host reboot tick."""
    root = ensure_data_layout(root)
    state = _load_state(root)
    state["updated_utc"] = _now_iso()
    out: dict[str, Any] = {
        "ok": True,
        "enabled": is_enabled(root),
        "dry_run": bool(dry_run) or not is_enabled(root),
        "utc": _now_iso(),
    }

    try:
        from .capture_pause import is_paused

        pause = is_paused(root) or {}
    except Exception:
        pause = {"active": False, "booth": False}
    if pause.get("active") and pause.get("booth"):
        out["action"] = "skipped_booth"
        out["pause"] = {k: pause.get(k) for k in ("booth", "why", "until_utc")}
        _save_state(state, root)
        return out

    cool_ok, cool_age_h = _cooldown_ok(state)
    out["cooldown_ok"] = cool_ok
    out["hours_since_reboot"] = cool_age_h
    if not cool_ok and not force_why:
        out["action"] = "cooldown"
        _save_state(state, root)
        return out

    # Finish a deferred reboot first (labeling finished → settle → reboot).
    if not force_why and state.get("pending"):
        pending_out = _maybe_fire_pending(state, root=root, dry_run=out["dry_run"])
        if pending_out is not None:
            out.update(pending_out)
            if not out.get("action"):
                out["action"] = pending_out.get("action") or "pending"
            return out

    label = labeling_busy(root)
    out["label"] = label
    avail = free_ram_gb()
    out["avail_gb"] = avail

    # Update RAM streak.
    now_ts = time.time()
    if avail is not None and avail < RAM_FLOOR_GB:
        if not state.get("ram_low_since_unix"):
            state["ram_low_since_unix"] = now_ts
        streak_s = now_ts - float(state["ram_low_since_unix"])
    else:
        state["ram_low_since_unix"] = None
        streak_s = 0.0
    out["ram_low_streak_s"] = round(streak_s, 1)
    out["ram_floor_gb"] = RAM_FLOOR_GB

    want_why: str | None = force_why
    local = datetime.now(ET)
    out["et"] = local.isoformat()
    daily_h, daily_m = daily_reboot_clock(root)
    out["daily_clock_et"] = f"{daily_h:02d}:{daily_m:02d}"
    out["daily_window"] = in_daily_window(local, root=root)
    out["label_window"] = in_label_schedule_window(local, root=root)

    if not want_why and in_daily_window(local, root=root):
        # One daily fire per local date.
        day_key = local.strftime("%Y-%m-%d")
        if state.get("last_daily_date") != day_key:
            want_why = f"daily_{daily_h:02d}{daily_m:02d}_et"

    if (
        not want_why
        and avail is not None
        and avail < RAM_FLOOR_GB
        and streak_s >= RAM_STREAK_MIN * 60.0
    ):
        soft = _soft_reclaim_ram(root=root)
        out["soft_reclaim"] = soft
        avail2 = soft.get("avail_gb_after")
        out["avail_gb_after_soft"] = avail2
        if avail2 is not None and float(avail2) >= RAM_FLOOR_GB:
            state["ram_low_since_unix"] = None
            out["action"] = "soft_reclaim_cleared_ram"
            _save_state(state, root)
            _audit("soft_reclaim_ok", root=root, avail_gb=avail2)
            return out
        want_why = f"ram_low_{avail}gb_{int(streak_s)}s"

    if not want_why:
        out["action"] = "idle"
        _save_state(state, root)
        return out

    # Daily recycle must not cut the label window even when the worker is idle
    # (Nov 26: label never spawned, 05:50 reboot still fired inside 02–06).
    if (
        not force_why
        and str(want_why).startswith("daily_")
        and in_label_schedule_window(local, root=root)
    ):
        out["action"] = "skipped_label_window"
        out["why"] = want_why
        _save_state(state, root)
        _audit("skipped_label_window", root=root, why=want_why)
        return out

    if label.get("busy"):
        defer = _defer_for_label(state, root=root, why=want_why, label=label)
        out.update(defer)
        return out

    # Daily date stamp before fire so a failed shutdown still won't spam.
    if want_why.startswith("daily_"):
        state["last_daily_date"] = local.strftime("%Y-%m-%d")
        _save_state(state, root)

    fired = _execute_reboot(root=root, why=want_why, dry_run=out["dry_run"])
    out.update(fired)
    if fired.get("soft_recycled"):
        out["action"] = "soft_recycle"
    elif fired.get("rebooted"):
        out["action"] = "reboot"
    elif fired.get("dry_run"):
        out["action"] = (
            "soft_recycle_dry_run"
            if fired.get("mode") == "soft"
            else "reboot_dry_run"
        )
    else:
        out["action"] = "reboot_failed"
    return out


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _python() -> Path:
    venv = _repo_root() / ".venv" / "Scripts" / "python.exe"
    return venv if venv.is_file() else Path(sys.executable)


def install_task(
    *,
    register: bool = False,
    enable: bool = True,
    repo: Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Write wrapper + optional Task Scheduler registration (1-min tick)."""
    repo = repo or _repo_root()
    root = ensure_data_layout(root)
    farm = farm_dir(root)
    farm.mkdir(parents=True, exist_ok=True)
    (root / "work" / "logs").mkdir(parents=True, exist_ok=True)
    if enable:
        set_enabled(True, root=root, why="install-task")
    py = _python()
    wrapper = farm / "run_host_reboot.cmd"
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f"set OHUSH_DATA_ROOT={root}",
                f"cd /d {repo}",
                f'"{py}" -m tools.windows_lab.host_reboot tick >> "{root}\\work\\logs\\host_reboot.log" 2>&1',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    hidden = farm / "run_host_reboot_hidden.vbs"
    hidden.write_text(
        "\r\n".join(
            [
                "' Hidden host reboot tick",
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.Run "cmd /c ""{wrapper}""", 0, True',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    ps1 = farm / "register_host_reboot.ps1"
    ps1.write_text(
        f"""# OHush host reboot — 1-min tick (daily ~06:10 ET after label + low-RAM 10m)
$ErrorActionPreference = "Stop"
$taskName = "OHushHostReboot"
$hidden = {json.dumps(str(hidden))}
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$hidden`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew -Hidden
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Output "Registered $taskName every 1 min"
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
            check=False,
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
        "enabled": is_enabled(root),
        "registered": registered,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Host reboot — daily + low-RAM, defer for labeling")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="Evaluate + maybe arm reboot")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--force", metavar="WHY", help="Force path (still respects labeling defer)")
    r = sub.add_parser(
        "recycle-bluestacks",
        help="Stop captures + hard-recycle HD-Players + relaunch (no Windows reboot)",
    )
    r.add_argument("--why", default="manual_hd_player_leak")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--no-relaunch", action="store_true")
    sub.add_parser("status", help="State + RAM + labeling")
    e = sub.add_parser("enable", help="Write enable flag (soft recycle; no Windows reboot)")
    e.add_argument("--off", action="store_true")
    e.add_argument("--why", default="")
    e.add_argument(
        "--windows-reboot",
        action="store_true",
        help="Opt in to real PC reboot (use with Autologon so farm returns)",
    )
    i = sub.add_parser("install-task", help="Write + optionally register 1-min task")
    i.add_argument("--register", action="store_true")
    i.add_argument("--no-enable", action="store_true")
    args = p.parse_args(argv)
    root = ensure_data_layout()
    if args.cmd == "status":
        state = _load_state(root)
        print(
            json.dumps(
                {
                    "enabled": is_enabled(root),
                    "windows_reboot": windows_reboot_allowed(root),
                    "mode": "windows" if windows_reboot_allowed(root) else "soft",
                    "avail_gb": free_ram_gb(),
                    "ram_floor_gb": RAM_FLOOR_GB,
                    "daily": f"{DAILY_HOUR:02d}:{DAILY_MINUTE:02d} ET ±{DAILY_WINDOW_MIN}m",
                    "in_daily_window": in_daily_window(),
                    "label": labeling_busy(root),
                    "state": state,
                },
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "enable":
        print(
            json.dumps(
                set_enabled(
                    not args.off,
                    root=root,
                    why=args.why,
                    windows_reboot=bool(getattr(args, "windows_reboot", False)),
                ),
                indent=2,
            )
        )
        return 0
    if args.cmd == "install-task":
        print(
            json.dumps(
                install_task(
                    register=bool(args.register),
                    enable=not bool(args.no_enable),
                    root=root,
                ),
                indent=2,
            )
        )
        return 0
    if args.cmd == "recycle-bluestacks":
        print(
            json.dumps(
                recycle_bluestacks_for_ram(
                    root=root,
                    why=str(args.why or "manual"),
                    dry_run=bool(args.dry_run),
                    relaunch=not bool(args.no_relaunch),
                    stop_captures=True,
                    force=True,
                ),
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "tick":
        print(
            json.dumps(
                tick(root=root, dry_run=bool(args.dry_run), force_why=args.force),
                indent=2,
                default=str,
            )
        )
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
