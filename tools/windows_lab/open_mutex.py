"""Fleet / per-port open mutex — one guide/nav open at a time.

Desk, farm recover, and heartbeat must not uiautomator-dump a port while an
open holds it. Contended multi-writer ADB is what storms ``adb_contended`` pages.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

MUTEX_NAME = "open_mutex.json"
DEFAULT_TTL_S = 180  # 3 minutes — matches start TTL
FLEET_KEY = "*"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / MUTEX_NAME


def _load(root: Path | None = None) -> dict[str, Any]:
    path = _path(root)
    if not path.is_file():
        return {"holds": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"holds": {}}
    if not isinstance(data, dict):
        return {"holds": {}}
    data.setdefault("holds", {})
    return data


def _save(data: dict[str, Any], root: Path | None = None) -> None:
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(data)
    data["updated_utc"] = _now_iso()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _norm_iid(instance_id: str, root: Path | None = None) -> str:
    try:
        from .instances import normalize_instance_id

        return normalize_instance_id(str(instance_id), root)
    except Exception:  # noqa: BLE001
        return str(instance_id or "")


def _expired(row: dict[str, Any], *, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    exp = float(row.get("expires_unix") or 0)
    return exp > 0 and now >= exp


def _purge_expired(data: dict[str, Any], *, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    holds = data.setdefault("holds", {})
    changed = False
    for key, row in list(holds.items()):
        if not isinstance(row, dict) or _expired(row, now=now):
            holds.pop(key, None)
            changed = True
    return changed


def get_hold(
    instance_id: str | None = None,
    *,
    root: Path | None = None,
) -> dict[str, Any] | None:
    """Return active hold for instance, or any fleet hold if instance_id is None."""
    root = ensure_data_layout(root)
    data = _load(root)
    now = time.time()
    if _purge_expired(data, now=now):
        _save(data, root)
    holds = data.get("holds") or {}
    if instance_id is None:
        # Prefer fleet-wide, else any port hold.
        row = holds.get(FLEET_KEY)
        if isinstance(row, dict) and not _expired(row, now=now):
            return dict(row)
        for row in holds.values():
            if isinstance(row, dict) and not _expired(row, now=now):
                return dict(row)
        return None
    iid = _norm_iid(instance_id, root)
    for key in (iid, FLEET_KEY):
        row = holds.get(key)
        if isinstance(row, dict) and not _expired(row, now=now):
            return dict(row)
    return None


def open_held(
    instance_id: str | None = None,
    *,
    root: Path | None = None,
) -> bool:
    return get_hold(instance_id, root=root) is not None


def skip_adb_reason(
    instance_id: str | None = None,
    *,
    root: Path | None = None,
) -> str | None:
    """Non-None ⇒ desk/farm must not Streamers-ADB this instance (or fleet)."""
    hold = get_hold(instance_id, root=root)
    if not hold:
        return None
    who = hold.get("job_id") or hold.get("holder_pid") or "?"
    iid = hold.get("instance_id") or instance_id or "fleet"
    return f"open_mutex:{iid}:{who}"


def acquire_open(
    instance_id: str,
    *,
    job_id: str | None = None,
    root: Path | None = None,
    ttl_s: float = DEFAULT_TTL_S,
    fleet: bool = True,
) -> dict[str, Any]:
    """Claim the open mutex. Fails if another open is in progress.

    ``fleet=True`` (default): only one open across the whole dual fleet.
    """
    root = ensure_data_layout(root)
    iid = _norm_iid(instance_id, root)
    now = time.time()
    data = _load(root)
    _purge_expired(data, now=now)
    holds = data.setdefault("holds", {})

    # Block if any other hold exists (fleet serialization).
    for key, row in list(holds.items()):
        if not isinstance(row, dict) or _expired(row, now=now):
            continue
        same_job = bool(job_id) and str(row.get("job_id") or "") == str(job_id)
        same_pid = int(row.get("holder_pid") or 0) == os.getpid()
        # Refresh only the same job (or same pid with no job id). Never let a
        # second job in this process steal / refresh another job's hold.
        if same_job or (same_pid and not row.get("job_id") and not job_id):
            row["expires_unix"] = now + float(ttl_s)
            row["refreshed_utc"] = _now_iso()
            holds[key] = row
            _save(data, root)
            return {"ok": True, "acquired": True, "refreshed": True, "hold": dict(row)}
        return {
            "ok": False,
            "acquired": False,
            "error": "open_mutex_held",
            "hold": dict(row),
            "lesson": (
                f"Open blocked: {row.get('instance_id')} job={row.get('job_id')} "
                "still holds the fleet open mutex — wait or release."
            ),
        }

    hold = {
        "instance_id": iid,
        "job_id": str(job_id) if job_id else None,
        "holder_pid": os.getpid(),
        "acquired_utc": _now_iso(),
        "expires_unix": now + float(ttl_s),
        "ttl_s": float(ttl_s),
        "fleet": bool(fleet),
    }
    key = FLEET_KEY if fleet else iid
    holds[key] = hold
    # Also stamp the instance key so per-port skip_adb_reason finds it fast.
    if fleet:
        holds[iid] = dict(hold)
    _save(data, root)
    return {"ok": True, "acquired": True, "hold": hold}


def release_open(
    instance_id: str | None = None,
    *,
    job_id: str | None = None,
    root: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Drop open mutex held by this job/pid (or force-clear)."""
    root = ensure_data_layout(root)
    data = _load(root)
    holds = data.setdefault("holds", {})
    now = time.time()
    _purge_expired(data, now=now)
    removed: list[str] = []
    iid = _norm_iid(instance_id, root) if instance_id else None
    for key, row in list(holds.items()):
        if not isinstance(row, dict):
            holds.pop(key, None)
            removed.append(key)
            continue
        if force:
            if iid is None or key in {iid, FLEET_KEY} or row.get("instance_id") == iid:
                holds.pop(key, None)
                removed.append(key)
            continue
        match_job = job_id and str(row.get("job_id") or "") == str(job_id)
        match_pid = int(row.get("holder_pid") or 0) == os.getpid()
        match_iid = iid is None or row.get("instance_id") == iid or key == iid
        if match_iid and (match_job or match_pid or job_id is None and match_pid):
            holds.pop(key, None)
            removed.append(key)
        elif match_job:
            holds.pop(key, None)
            removed.append(key)
    _save(data, root)
    return {"ok": True, "removed": removed}


def force_clear(root: Path | None = None) -> dict[str, Any]:
    """Bleed-stop: drop every open mutex hold."""
    return release_open(None, root=root, force=True)
