"""Keep core OHush Scheduled Tasks enabled.

Labeling / booth must NEVER Disable-ScheduledTask. Overnight is a soft
``do_record=False`` gate; booth is ``capture_pause --booth``. Agents that
disabled desk for olympics/smoke and forgot to re-enable left the farm dark.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _hidden_creationflags() -> int:
    """Windows: CREATE_NO_WINDOW so heal PowerShell never flashes a console."""
    return 0x08000000 if os.name == "nt" else 0

from .config import ensure_data_layout
from .coverage_farm import indexes_dir

# Desk is the sole ADB command center. Parallel run-due / farm-loop / fleet
# writers reopened and healed the same players every minute (who's-on-first).
CORE_TASKS = (
    "OHushDeskOrchestrator",
    # 1-min outcome check: start missing takes when must_record; no ADB dump.
    "OHushTapeWatchdog",
    # 4h demand revise — next 12–48h board; desk only consumes.
    "OHushScheduleBuilder",
    # Daily ~06:10 ET (after label window) + low-RAM host reboot (defers while labeling).
    "OHushHostReboot",
)

# Keep disabled — desk tick owns schedule run-due + triage. Re-enable only by
# explicit owner action after the command center is proven.
PARALLEL_ADB_TASKS = (
    "OHushCaptureFarmRunDue",
    "OHushFarmLoop",
    "OHushFleetAgent",
    "OHushFleetOrchestrator",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def task_states() -> dict[str, str]:
    """Return {task_name: State} via PowerShell (empty if query fails)."""
    all_names = tuple(dict.fromkeys((*CORE_TASKS, *PARALLEL_ADB_TASKS)))
    names = ",".join(f"'{t}'" for t in all_names)
    ps = (
        f"Get-ScheduledTask -TaskName {names} -ErrorAction SilentlyContinue | "
        "ForEach-Object { $_.TaskName + '=' + $_.State }"
    )
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=_hidden_creationflags(),
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    out: dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def desk_cron_hold_path(root: Path | None = None) -> Path:
    """Owner/agent stop file — desk must not re-enable or tick while present."""
    return indexes_dir(ensure_data_layout(root)) / "desk_cron_hold.json"


def desk_cron_held(root: Path | None = None) -> dict[str, Any] | None:
    path = desk_cron_hold_path(root)
    if not path.is_file():
        return None
    try:
        import json

        row = json.loads(path.read_text(encoding="utf-8"))
        return row if isinstance(row, dict) else {"path": str(path)}
    except Exception:
        return {"path": str(path), "why": "hold_file_present"}


def ensure_ohush_tasks_enabled(*, root: Path | None = None) -> dict[str, Any]:
    """Enable desk; disable parallel ADB thrashers. Idempotent every desk tick."""
    root = ensure_data_layout(root)
    before = task_states()
    enabled: list[str] = []
    disabled: list[str] = []
    errors: list[str] = []
    hold = desk_cron_held(root)
    if hold:
        # Owner/agent emergency stop — do not fight Disable-ScheduledTask.
        return {
            "ok": True,
            "checked_utc": _now(),
            "before": before,
            "after": before,
            "reenabled": [],
            "disabled_parallel": [],
            "errors": [],
            "skipped": True,
            "reason": "desk_cron_hold",
            "hold": hold,
        }
    for name in CORE_TASKS:
        state = before.get(name) or ""
        if state.lower() == "disabled":
            try:
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-WindowStyle",
                        "Hidden",
                        "-Command",
                        f"Enable-ScheduledTask -TaskName '{name}' -ErrorAction Stop; "
                        f"(Get-ScheduledTask -TaskName '{name}').State",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                    creationflags=_hidden_creationflags(),
                )
                if proc.returncode != 0:
                    errors.append(f"{name}:{(proc.stderr or proc.stdout or 'enable_failed').strip()}")
                else:
                    enabled.append(name)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}:{exc}")
    # Stop who's-on-first: run-due / farm-loop / fleet must not ADB beside desk.
    for name in PARALLEL_ADB_TASKS:
        state = (before.get(name) or "").lower()
        if state and state != "disabled":
            try:
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-WindowStyle",
                        "Hidden",
                        "-Command",
                        f"Disable-ScheduledTask -TaskName '{name}' -ErrorAction Stop; "
                        f"(Get-ScheduledTask -TaskName '{name}').State",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                    creationflags=_hidden_creationflags(),
                )
                if proc.returncode != 0:
                    errors.append(
                        f"disable:{name}:{(proc.stderr or proc.stdout or 'disable_failed').strip()}"
                    )
                else:
                    disabled.append(name)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"disable:{name}:{exc}")
    after = task_states()
    out = {
        "ok": not errors,
        "checked_utc": _now(),
        "before": before,
        "after": after,
        "reenabled": enabled,
        "disabled_parallel": disabled,
        "errors": errors,
        "lesson": (
            "Desk orchestrator is the sole ADB command center. "
            "ScheduleBuilder (4h) revises the next 12–48h board; desk only consumes. "
            "TapeWatchdog (1m) starts missing takes when must_record — no dumps. "
            "Parallel RunDue/FarmLoop/Fleet stay disabled; use booth for agent ADB. "
            "02:00–06:00 ET labelling is desk overnight_verdict_spawn (not FarmLoop)."
        ),
    }
    if enabled or errors:
        path = indexes_dir(root) / "ohush_tasks_heal.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            import json

            f.write(json.dumps(out) + "\n")
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    p = argparse.ArgumentParser(description="Ensure OHush Scheduled Tasks stay enabled")
    p.add_argument("--status", action="store_true", help="Print states only")
    args = p.parse_args(argv)
    if args.status:
        print(json.dumps({"tasks": task_states()}, indent=2))
        return 0
    print(json.dumps(ensure_ohush_tasks_enabled(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
