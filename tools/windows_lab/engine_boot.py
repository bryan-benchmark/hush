"""Boot one BlueStacks player when that player is actually gone.

The seat already launches a player whose ADB connect failed. A capture that
is stuck in ``starting_`` still counts as a live lock, so the launch is
refused and the same start is tried again every minute.

This check runs in that seat step. It acts only when this player's window
and its ADB serial are both gone. A tape whose audio heartbeat is still
capturing is left alone. Another player's window, lock, and hold are not
touched.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

BOOT_COOLDOWN_S = 180.0
_HEARTBEAT_FRESH_S = 1200.0
_YOUNG_SESSION_S = 180.0


def command_is_instance(cmdline: str, instance_id: str) -> bool:
    """True when a capture command names this instance and not a longer one.

    ``--instance Nougat32`` must not match ``--instance Nougat32_1``.
    """
    if not cmdline or not instance_id:
        return False
    return (
        re.search(
            rf"--instance(?:=|\s+){re.escape(instance_id)}(?!\w)",
            cmdline,
        )
        is not None
    )


def window_is_up(title: str, titles: list[str]) -> bool:
    """Exact window title. Player 0's name is a prefix of Player 1's."""
    needle = str(title or "").strip().lower()
    if not needle:
        return False
    return any(str(t).strip().lower() == needle for t in titles)


def _boot_path(root: Path) -> Path:
    return root / "work" / "logs" / "engine_boot.json"


def _load_boots(root: Path) -> dict[str, Any]:
    path = _boot_path(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_boots(root: Path, state: dict[str, Any]) -> None:
    path = _boot_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _cooldown_active(instance_id: str, root: Path) -> bool:
    row = _load_boots(root).get(instance_id)
    if not isinstance(row, dict):
        return False
    try:
        at = datetime.fromisoformat(str(row.get("utc") or ""))
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - at).total_seconds()
    return 0 <= age < BOOT_COOLDOWN_S


def _note_boot(instance_id: str, root: Path) -> None:
    state = _load_boots(root)
    state[instance_id] = {"utc": datetime.now(timezone.utc).isoformat()}
    _save_boots(root, state)


def _adb_devices(instance: dict[str, Any]) -> tuple[bool, str]:
    """HD-Adb device list. A failed command is not 'player down'."""
    from .instances import _run, _which_adb

    try:
        adb_bin = _which_adb(instance.get("_registry"))
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    code, out = _run([adb_bin, "devices"], timeout=15.0)
    if code != 0:
        return False, out
    return True, out


def serial_is_up(serial: str, devices_text: str) -> bool:
    want = str(serial or "").strip()
    if not want:
        return False
    for line in devices_text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == want and parts[1] == "device":
            return True
    return False


def _titles() -> list[str] | None:
    """None when the window list itself failed. An empty list is a failure too."""
    from .instances import window_titles

    try:
        titles = window_titles()
    except Exception:
        return None
    if not titles:
        return None
    return titles


def _running_engines() -> tuple[bool, list[str]]:
    from .instances import list_running_engines

    try:
        names = list(list_running_engines() or [])
    except Exception:
        return False, []
    return True, names


def tape_is_capturing(instance_id: str, *, root: Path) -> bool:
    """True when this box has a real session whose audio is still being written.

    A ``starting_`` lock is a capture that has not produced a session. It is
    not a tape to protect.
    """
    from .locks import get_lock

    lock = get_lock("streamers", instance_id, root=root)
    if not lock:
        return False
    sid = str(lock.get("session_id") or "")
    if not sid or sid.startswith("starting_"):
        return False
    session_dir = ensure_data_layout(root) / "authorized_sources" / sid
    hb = session_dir / "_audio_heartbeat.json"
    if not hb.is_file():
        acquired = str(lock.get("acquired_utc") or "")
        if not acquired:
            return True
        try:
            age = (
                datetime.now(timezone.utc) - datetime.fromisoformat(acquired)
            ).total_seconds()
        except ValueError:
            return True
        return age < _YOUNG_SESSION_S
    try:
        data = json.loads(hb.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    state = str(data.get("state") or "")
    if state in {"done", "stopped", "error"}:
        return False
    try:
        return (time.time() - hb.stat().st_mtime) < _HEARTBEAT_FRESH_S
    except OSError:
        return True


def _capture_pids(instance_id: str) -> list[int]:
    if os.name != "nt":
        return []
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match '^python' -and $_.CommandLine } | "
        "ForEach-Object { $_.ProcessId.ToString() + \"`t\" + $_.CommandLine }"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            errors="ignore",
            timeout=20,
        )
    except Exception:
        return []
    pids: list[int] = []
    self_pid = os.getpid()
    for line in raw.splitlines():
        pid_s, _, cmd = line.partition("\t")
        pid_s = pid_s.strip()
        if not pid_s.isdigit():
            continue
        pid = int(pid_s)
        if pid == self_pid or not command_is_instance(cmd, instance_id):
            continue
        pids.append(pid)
    return pids


def _release_stuck_start(instance_id: str, *, root: Path) -> dict[str, Any]:
    """Stop this instance's capture processes and drop its lock.

    The pid match is the whole instance id, so player 0 cannot take player 1.
    """
    from .farm_ops import _kill_pids
    from .locks import release

    pids = _capture_pids(instance_id)
    killed = _kill_pids(pids) if pids else []
    release("streamers", instance_id, root=root)
    return {"killed_pids": killed}


def player_is_down(instance: dict[str, Any]) -> dict[str, Any]:
    """Both signals required. A failed probe stays unknown and does not boot."""
    serial = str(instance.get("adb_serial") or "")
    title = str(instance.get("window_title") or "")
    list_ok, devices = _adb_devices(instance)
    titles = _titles()
    if not list_ok or titles is None:
        return {"down": False, "why": "probe_failed"}
    adb_up = serial_is_up(serial, devices)
    window_up = window_is_up(title, titles)
    if adb_up or window_up:
        return {
            "down": False,
            "why": "up",
            "adb_up": adb_up,
            "window_up": window_up,
        }
    return {"down": True, "why": "window_and_adb_gone", "adb_up": False, "window_up": False}


def boot_dead_player(instance_id: str, *, root: Path) -> dict[str, Any]:
    """Prepare one dead player so the seat's existing launch can run.

    Does not launch BlueStacks itself. The seat launches after ``action`` is
    ``boot``. ``leave_tape`` and ``cooldown`` mean the seat must not launch
    and must not wait out a dead connect.
    """
    from .instances import get_instance
    from .schedule_walk import clear_playback_hold

    root = ensure_data_layout(root)
    inst = get_instance(instance_id, root=root)
    probe = player_is_down(inst)
    if not probe.get("down"):
        return {"action": "up" if probe.get("why") == "up" else "unknown", **probe}
    if tape_is_capturing(instance_id, root=root):
        return {"action": "leave_tape", "down": True}
    if _cooldown_active(instance_id, root):
        return {"action": "cooldown", "down": True}
    _note_boot(instance_id, root)
    released = _release_stuck_start(instance_id, root=root)
    cleared = clear_playback_hold(instance_id, root=root)
    stopped = False
    engine = str(inst.get("engine") or instance_id)
    listed, running = _running_engines()
    if listed and engine in running:
        from .instances import stop_bluestacks

        stop = stop_bluestacks(instance_id, root=root, hard=False)
        stopped = bool(stop.get("ok"))
    return {
        "action": "boot",
        "down": True,
        "released": True,
        "killed_pids": released.get("killed_pids") or [],
        "cleared_hold": cleared,
        "stopped": stopped,
    }
