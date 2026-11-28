"""Machine-scoped snapshot for fleet heartbeats (Lab 1 first, then any node)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .fleet_node import ensure_node


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _stream_rows(root: Path) -> list[dict[str, Any]]:
    """Compact per-instance view from locks + registry (no ADB thrash)."""
    from .config import active_locks_path
    from .instances import list_instances

    raw_locks = _read_json(active_locks_path(root)) or {}
    locks = raw_locks.get("locks") if isinstance(raw_locks, dict) else {}
    if not isinstance(locks, dict):
        locks = {}
    rows: list[dict[str, Any]] = []
    for inst in list_instances(root) or []:
        iid = str(inst.get("id") or "")
        if not iid:
            continue
        enabled = bool(inst.get("enabled", True))
        # Locks are keyed by resource_key e.g. streamers:Nougat32 — match suffix.
        lock_d: dict[str, Any] = {}
        for key, val in locks.items():
            if not isinstance(val, dict):
                continue
            if str(key).endswith(iid) or val.get("resource_id") == iid or val.get("instance_id") == iid:
                lock_d = val
                break
        rows.append(
            {
                "instance_id": iid,
                "enabled": enabled,
                "player": inst.get("player"),
                "adb_port": inst.get("adb_port"),
                "locked": bool(lock_d),
                "session_id": lock_d.get("session_id"),
                "channel_id": lock_d.get("channel_id") or lock_d.get("channel"),
                "label": lock_d.get("label") or lock_d.get("program"),
                "job_id": lock_d.get("job_id"),
                "pid": lock_d.get("pid"),
                "started_utc": lock_d.get("started_utc") or lock_d.get("acquired_utc"),
            }
        )
    return rows


def _booth(root: Path) -> dict[str, Any]:
    try:
        from .capture_pause import is_paused

        return is_paused(root=root)
    except Exception as exc:  # noqa: BLE001
        return {"active": False, "error": str(exc)}


def _tasks() -> dict[str, str]:
    try:
        from .ohush_tasks import task_states

        return task_states()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _schedule_hint(root: Path) -> dict[str, Any]:
    path = ensure_data_layout(root) / "indexes" / "recording_schedule.json"
    raw = _read_json(path)
    if not isinstance(raw, dict):
        return {"ok": False, "why": "no_recording_schedule"}
    assignments = raw.get("assignments") or raw.get("now") or []
    compact: list[dict[str, Any]] = []
    if isinstance(assignments, list):
        for a in assignments[:12]:
            if not isinstance(a, dict):
                continue
            compact.append(
                {
                    "instance_id": a.get("instance_id") or a.get("player"),
                    "channel_id": a.get("channel_id") or a.get("channel"),
                    "label": a.get("label") or a.get("title"),
                    "job_id": a.get("job_id"),
                    "status": a.get("status"),
                }
            )
    return {
        "ok": True,
        "updated_utc": raw.get("updated_utc") or raw.get("generated_utc"),
        "mode": raw.get("mode") or raw.get("window"),
        "assignments": compact,
    }


def _stream_status_hint(root: Path) -> dict[str, Any]:
    path = ensure_data_layout(root) / "indexes" / "stream_status.json"
    raw = _read_json(path)
    if not isinstance(raw, dict):
        return {"ok": False}
    fleet = raw.get("fleet") or raw.get("instances") or []
    rows: list[dict[str, Any]] = []
    if isinstance(fleet, list):
        for r in fleet[:16]:
            if not isinstance(r, dict):
                continue
            rows.append(
                {
                    "instance_id": r.get("instance_id") or r.get("id"),
                    "root_cause": r.get("root_cause") or r.get("status"),
                    "channel_id": r.get("channel_id") or r.get("channel"),
                    "picture_ok": r.get("picture_ok"),
                    "audio_ok": r.get("audio_ok"),
                    "healthy": r.get("healthy") if "healthy" in r else r.get("ok"),
                }
            )
    return {"ok": True, "updated_utc": raw.get("updated_utc"), "fleet": rows}


def collect_node_snapshot(root: Path | None = None, *, deep_probe: bool = False) -> dict[str, Any]:
    """Build the 1-min heartbeat payload. Avoid ADB unless ``deep_probe``."""
    root = ensure_data_layout(root)
    node = ensure_node(root)
    mem: dict[str, Any] = {}
    util: dict[str, Any] = {}
    try:
        from .farm_resources import host_util_snapshot, memory_snapshot

        mem = memory_snapshot()
        util = host_util_snapshot(force=True)
    except Exception as exc:  # noqa: BLE001
        mem = {"ok": False, "error": str(exc)}
        util = {"ok": False, "error": str(exc)}

    daypart: dict[str, Any] = {}
    mode: dict[str, Any] = {}
    try:
        from .fleet_daypart import ensure_daypart, node_mode

        daypart = ensure_daypart(root)
        mode = node_mode(root=root)
    except Exception as exc:  # noqa: BLE001
        daypart = {"error": str(exc)}
        mode = {"error": str(exc)}

    out: dict[str, Any] = {
        "schema": "fleet_heartbeat_v1",
        "utc": _now(),
        "machine_id": node.get("machine_id"),
        "display_name": node.get("display_name"),
        "roles": list(node.get("roles") or []),
        "max_streams": node.get("max_streams"),
        "firebase_project": node.get("firebase_project") or "hushdev",
        "daypart": daypart,
        "node_mode": mode,
        "streams": _stream_rows(root),
        "schedule": _schedule_hint(root),
        "stream_status": _stream_status_hint(root),
        "booth": _booth(root),
        "tasks": _tasks(),
        "memory": mem,
        "host_util": util,
        "deep_probe": bool(deep_probe),
    }
    if deep_probe:
        probes: list[dict[str, Any]] = []
        try:
            from .heartbeat_fix import probe_heartbeat

            for row in out["streams"]:
                if not row.get("enabled"):
                    continue
                iid = str(row.get("instance_id") or "")
                sid = row.get("session_id")
                try:
                    probes.append(
                        probe_heartbeat(
                            iid,
                            session_id=str(sid) if sid else None,
                            root=root,
                            save_shot=False,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    probes.append({"instance_id": iid, "ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            probes = [{"ok": False, "error": str(exc)}]
        out["probes"] = probes
    return out


def snapshot_health(snap: dict[str, Any]) -> str:
    """green | yellow | red for dashboard strip."""
    tasks = snap.get("tasks") or {}
    if isinstance(tasks, dict) and tasks.get("error"):
        return "yellow"
    mem = snap.get("memory") or {}
    if isinstance(mem, dict) and mem.get("ok") and mem.get("allow_record") is False:
        return "yellow"
    status = snap.get("stream_status") or {}
    fleet = status.get("fleet") if isinstance(status, dict) else None
    if isinstance(fleet, list):
        for r in fleet:
            if not isinstance(r, dict):
                continue
            rc = str(r.get("root_cause") or "").lower()
            if rc and rc not in {"ok", "healthy", "live", "recording", ""}:
                if any(tok in rc for tok in ("dead", "down", "broken", "stale", "wrong")):
                    return "red"
                return "yellow"
    booth = snap.get("booth") or {}
    if isinstance(booth, dict) and booth.get("active") and booth.get("booth"):
        return "yellow"
    return "green"
