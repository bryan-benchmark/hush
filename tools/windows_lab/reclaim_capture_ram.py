"""Reclaim host RAM by killing orphan capture trees (not live lock holders).

Under thrash the desk used to only unload Ollama vision — useless when the
pile-up is orphan ``session start`` / ffmpeg / ProcessLoopbackNative (often
pytest Temp leaks or stacked ON_AIR punches).

Safe always:
  - Any ffmpeg / loopback / python whose cmdline mentions pytest Temp
  - Duplicate desk tick / schedule audit / farm_episode_viewer (keep newest)

Under execute (RAM reclaim):
  - ``session start`` PIDs that are not a capture-lock holder (keep holders)
  - ffmpeg / loopback writing under pytest Temp (already covered)
  - ffmpeg / loopback whose out path is ON_AIR under Temp, or session folder
    not referenced by any active lock session_id
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

PYTEST_MARKERS = (
    "pytest-of-",
    "\\pytest-",
    "/pytest-",
    "pytest_cache",
)

DEDUP_MARKERS = (
    ("desk_tick", ("-m tools.windows_lab desk tick", "windows_lab desk tick")),
    ("schedule_audit", ("schedule audit",)),
    ("farm_episode_viewer", ("farm_episode_viewer",)),
)

INSTANCE_RE = re.compile(
    r"--instance(?:\s+|=)(?P<iid>[A-Za-z0-9_]+)",
    re.IGNORECASE,
)
SESSION_DIR_RE = re.compile(
    r"(streamers_\d{8}T\d{6}Z_[A-Za-z0-9_]+)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(event: str, *, detail: str = "", extra: dict[str, Any] | None = None, root: Path | None = None) -> None:
    try:
        from .farm_ops import emit

        emit(event, detail=detail or event, ok=True, extra=extra, root=root)
    except Exception:
        pass


def _lock_protected(root: Path | None = None) -> dict[str, Any]:
    """PIDs / session_ids that must not be killed."""
    holder_pids: set[int] = set()
    session_ids: set[str] = set()
    instance_ids: set[str] = set()
    try:
        from .locks import reclaim_dead_locks
        from .config import active_locks_path

        reclaim_dead_locks(root)
        path = active_locks_path(root)
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            for row in (data.get("locks") or {}).values():
                if not isinstance(row, dict):
                    continue
                try:
                    holder_pids.add(int(row.get("holder_pid") or 0))
                except (TypeError, ValueError):
                    pass
                sid = str(row.get("session_id") or "").strip()
                if sid and not sid.startswith("starting_"):
                    session_ids.add(sid)
                rid = str(row.get("resource_id") or "").strip()
                if rid:
                    instance_ids.add(rid)
    except Exception as exc:  # noqa: BLE001
        return {
            "holder_pids": holder_pids,
            "session_ids": session_ids,
            "instance_ids": instance_ids,
            "error": str(exc),
        }
    holder_pids.discard(0)
    return {
        "holder_pids": holder_pids,
        "session_ids": session_ids,
        "instance_ids": instance_ids,
    }


def _cim_processes(names: list[str]) -> list[dict[str, Any]]:
    """List processes via CIM — avoids psutil process_iter hang under thrash."""
    if not names:
        return []
    # Build a Filter that works for a few names.
    clauses = " OR ".join(f"Name='{n}'" for n in names)
    ps = (
        f"Get-CimInstance Win32_Process -Filter \"{clauses}\" | "
        "Select-Object Name,ProcessId,CommandLine,CreationDate | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps,
            ],
            text=True,
            timeout=45.0,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        return [{"error": str(exc)}]
    raw = (out or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    rows: list[dict[str, Any]] = []
    for row in data or []:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("ProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        rows.append(
            {
                "name": str(row.get("Name") or ""),
                "pid": pid,
                "cmd": str(row.get("CommandLine") or ""),
                "created": str(row.get("CreationDate") or ""),
            }
        )
    return rows


def _is_pytest_cmd(cmd: str) -> bool:
    low = cmd.replace("/", "\\").lower()
    return any(m.lower() in low for m in PYTEST_MARKERS)


def _session_token(cmd: str) -> str | None:
    m = SESSION_DIR_RE.search(cmd.replace("/", "\\"))
    return m.group(1) if m else None


def _instance_from_cmd(cmd: str) -> str | None:
    m = INSTANCE_RE.search(cmd)
    if m:
        return m.group("iid")
    # Infer from session folder …_Nougat32 / …_Nougat32_1
    tok = _session_token(cmd)
    if not tok:
        return None
    for iid in ("Nougat32_1", "Nougat32", "Tiramisu64"):
        if tok.endswith("_" + iid) or f"_{iid}\\" in cmd or f"_{iid}/" in cmd:
            return iid
    if "Nougat32_1" in cmd:
        return "Nougat32_1"
    if "Nougat32" in cmd:
        return "Nougat32"
    return None


def _kill_pid(pid: int) -> dict[str, Any]:
    if pid <= 0 or pid == os.getpid():
        return {"pid": pid, "ok": False, "error": "refused"}
    try:
        # taskkill is reliable on Windows; /T kills children (ffmpeg under python).
        r = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=20.0,
        )
        return {
            "pid": pid,
            "ok": r.returncode == 0,
            "rc": r.returncode,
            "stdout": (r.stdout or "")[:200],
            "stderr": (r.stderr or "")[:200],
        }
    except Exception as exc:  # noqa: BLE001
        return {"pid": pid, "ok": False, "error": str(exc)}


def plan_reclaim(
    root: Path | None = None,
    *,
    aggressive: bool = True,
) -> dict[str, Any]:
    """Build kill plan without executing."""
    root = ensure_data_layout(root)
    prot = _lock_protected(root)
    holders: set[int] = set(prot.get("holder_pids") or set())
    sessions: set[str] = set(prot.get("session_ids") or set())
    rows = _cim_processes(
        ["python.exe", "ffmpeg.exe", "ProcessLoopbackNative.exe"]
    )
    if rows and rows[0].get("error") and len(rows) == 1:
        return {"ok": False, "error": rows[0]["error"], "kill": [], "keep": [], "protected": prot}

    kill: list[dict[str, Any]] = []
    keep: list[dict[str, Any]] = []
    seen_pid: set[int] = set()

    def mark_kill(row: dict[str, Any], why: str) -> None:
        pid = int(row["pid"])
        if pid in holders:
            keep.append({**row, "why": f"lock_holder_skip:{why}"})
            return
        if pid in seen_pid:
            return
        seen_pid.add(pid)
        kill.append({**row, "why": why})

    def mark_keep(row: dict[str, Any], why: str) -> None:
        keep.append({**row, "why": why})

    # Pass 1: pytest leaks — always.
    for row in rows:
        cmd = row.get("cmd") or ""
        if _is_pytest_cmd(cmd):
            mark_kill(row, "pytest_temp_leak")

    # Pass 2: dedupe desk/audit/viewer — keep newest CreationDate.
    for label, markers in DEDUP_MARKERS:
        group = [
            r
            for r in rows
            if r["pid"] not in seen_pid
            and any(m in (r.get("cmd") or "") for m in markers)
        ]
        if len(group) <= 1:
            continue
        group.sort(key=lambda r: r.get("created") or "", reverse=True)
        mark_keep(group[0], f"dedupe_keep_{label}")
        for r in group[1:]:
            mark_kill(r, f"dedupe_{label}")

    if aggressive:
        # Pass 3: session start orphans (not lock holders).
        starts = [
            r
            for r in rows
            if r["pid"] not in seen_pid
            and "session start" in (r.get("cmd") or "")
            and "tools.windows_lab" in (r.get("cmd") or "").replace("\\", "/")
        ]
        for r in starts:
            mark_kill(r, "orphan_session_start")

        # Pass 4: capture helpers whose session folder is not lock-protected
        # (and not clearly a live authorized_sources lock session).
        for r in rows:
            if r["pid"] in seen_pid:
                continue
            name = (r.get("name") or "").lower()
            if name not in {"ffmpeg.exe", "processloopbacknative.exe"}:
                continue
            cmd = r.get("cmd") or ""
            if _is_pytest_cmd(cmd):
                mark_kill(r, "pytest_temp_leak")
                continue
            tok = _session_token(cmd)
            if tok and tok in sessions:
                mark_keep(r, "lock_session")
                continue
            if tok and sessions and tok not in sessions:
                # Stale take folder still recording after lock moved/dropped.
                mark_kill(r, "stale_session_folder")
                continue
            if "ON_AIR" in cmd.upper() and "authorized_sources" not in cmd.replace("/", "\\"):
                mark_kill(r, "on_air_non_auth")
                continue
            mark_keep(r, "capture_helper_keep")

    plan = {
        "ok": True,
        "utc": _now_iso(),
        "protected": {
            "holder_pids": sorted(holders),
            "session_ids": sorted(sessions),
            "instance_ids": sorted(prot.get("instance_ids") or []),
        },
        "kill": kill,
        "keep": keep,
        "scanned": len(rows),
        "aggressive": aggressive,
    }
    return plan


def execute_reclaim(
    root: Path | None = None,
    *,
    aggressive: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Plan + optionally kill. Returns before/after memory snapshot."""
    root = ensure_data_layout(root)
    from .farm_resources import memory_snapshot, reclaim_vision_ram

    before = memory_snapshot()
    plan = plan_reclaim(root, aggressive=aggressive)
    killed: list[dict[str, Any]] = []
    if plan.get("ok") and not dry_run:
        for row in plan.get("kill") or []:
            res = _kill_pid(int(row["pid"]))
            killed.append({**row, "kill": res})
            time.sleep(0.05)
    vision = None
    if not dry_run:
        try:
            vision = reclaim_vision_ram()
        except Exception as exc:  # noqa: BLE001
            vision = {"ok": False, "error": str(exc)}
    # Brief pause so WorkingSet can fall before we re-measure.
    if killed and not dry_run:
        time.sleep(0.8)
    after = memory_snapshot()
    out = {
        "ok": bool(plan.get("ok")),
        "dry_run": dry_run,
        "utc": _now_iso(),
        "before": before,
        "after": after,
        "killed_n": sum(1 for k in killed if (k.get("kill") or {}).get("ok")),
        "planned_n": len(plan.get("kill") or []),
        "killed": killed if not dry_run else [],
        "plan": plan if dry_run else {k: plan.get(k) for k in ("protected", "scanned", "aggressive", "kill")},
        "vision": vision,
        "delta_avail_gb": round(
            float(after.get("avail_gb") or 0) - float(before.get("avail_gb") or 0),
            2,
        ),
    }
    _emit(
        "reclaim_capture_ram",
        detail=(
            f"killed={out['killed_n']}/{out['planned_n']} "
            f"avail {before.get('avail_gb')}→{after.get('avail_gb')} "
            f"dry_run={dry_run}"
        ),
        extra={
            "killed_n": out["killed_n"],
            "planned_n": out["planned_n"],
            "delta_avail_gb": out["delta_avail_gb"],
            "dry_run": dry_run,
            "whys": [k.get("why") for k in (plan.get("kill") or [])][:20],
        },
        root=root,
    )
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="reclaim-ram")
    p.add_argument("--dry-run", action="store_true", help="Plan only")
    p.add_argument(
        "--execute",
        action="store_true",
        help="Kill planned orphans (default if neither flag)",
    )
    p.add_argument(
        "--safe-only",
        action="store_true",
        help="Only pytest leaks + dedupe (no orphan session_start kill)",
    )
    args = p.parse_args(argv)
    dry = bool(args.dry_run) and not bool(args.execute)
    if not args.dry_run and not args.execute:
        # Default to execute when invoked as the reclaim CLI.
        dry = False
    out = execute_reclaim(aggressive=not args.safe_only, dry_run=dry)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
