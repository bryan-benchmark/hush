"""Per-instance pipeline lease — one mutator (desk/watchdog/run-due) at a time."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

# Retune (stop + open + proof + start) routinely exceeds 3 minutes.
# Desk open timeout is ~120s; 480s leases from hung restarts blocked the other seat.
DEFAULT_TTL_S = float(os.environ.get("OHUSH_PIPELINE_LEASE_TTL_S") or 180.0)


def _now() -> float:
    return time.time()


def _lease_path(root: Path, instance_id: str) -> Path:
    d = ensure_data_layout(root) / "farm" / "pipeline_leases"
    d.mkdir(parents=True, exist_ok=True)
    safe = str(instance_id or "unknown").replace("/", "_").replace("\\", "_")
    return d / f"{safe}.lease"


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        pass
    try:
        if os.name == "nt":
            import ctypes

            k32 = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if handle:
                k32.CloseHandle(handle)
                return True
            # OpenProcess failed — distinguish not-found vs access denied.
            err = int(k32.GetLastError() or 0)
            # 5 = ACCESS_DENIED (process exists), 87 = invalid param
            if err in {5, 87}:
                return err == 5
            return False
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def read_lease(instance_id: str, *, root: Path | None = None) -> dict[str, Any] | None:
    root = ensure_data_layout(root)
    path = _lease_path(root, instance_id)
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        row = json.loads(raw)
    except Exception:
        return None
    return row if isinstance(row, dict) else None


def lease_held(
    instance_id: str, *, root: Path | None = None, ttl_s: float = DEFAULT_TTL_S
) -> dict[str, Any]:
    """Whether another pipeline owns this box."""
    del ttl_s  # until_unix on the row is authoritative
    row = read_lease(instance_id, root=root)
    if not row:
        return {"held": False, "why": "none"}
    until = float(row.get("until_unix") or 0)
    pid = row.get("pid")
    if _now() > until or not _pid_alive(pid):
        try:
            _lease_path(ensure_data_layout(root), instance_id).unlink(missing_ok=True)
        except TypeError:
            p = _lease_path(ensure_data_layout(root), instance_id)
            if p.is_file():
                p.unlink()
        except OSError:
            pass
        return {"held": False, "why": "stale"}
    return {
        "held": True,
        "why": "active",
        "owner": row.get("owner"),
        "pid": pid,
        "purpose": row.get("purpose"),
        "remaining_s": max(0.0, until - _now()),
    }


def acquire_lease(
    instance_id: str,
    *,
    owner: str,
    purpose: str,
    root: Path | None = None,
    ttl_s: float = DEFAULT_TTL_S,
) -> dict[str, Any]:
    """O_EXCL lease. Returns ok=False if another live owner holds it."""
    root = ensure_data_layout(root)
    path = _lease_path(root, instance_id)
    held = lease_held(instance_id, root=root, ttl_s=ttl_s)
    if held.get("held"):
        # Same PID may renew / re-enter.
        if int(held.get("pid") or 0) == os.getpid():
            return renew_lease(
                instance_id, root=root, owner=owner, purpose=purpose, ttl_s=ttl_s
            )
        # Hung restart after open_timeout left a live-looking lease — steal
        # when remaining budget is most of a fresh TTL (holder stuck mid-open).
        rem = float(held.get("remaining_s") or 0)
        if rem > float(ttl_s) * 0.5 and str(held.get("owner") or "").startswith(
            "restart_frozen_take"
        ):
            try:
                _lease_path(root, instance_id).unlink(missing_ok=True)  # type: ignore[call-arg]
            except TypeError:
                p = _lease_path(root, instance_id)
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
            else:
                held = {"held": False, "why": "stolen_stuck_restart"}
        if held.get("held"):
            return {"ok": False, "skipped": True, "reason": "lease_held", **held}
    payload = {
        "instance_id": instance_id,
        "owner": str(owner),
        "purpose": purpose,
        "pid": os.getpid(),
        "acquired_utc": datetime.now(timezone.utc).isoformat(),
        "until_unix": _now() + float(ttl_s),
        "ttl_s": float(ttl_s),
    }
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, json.dumps(payload).encode("utf-8"))
        finally:
            os.close(fd)
        return {"ok": True, **payload}
    except FileExistsError:
        held2 = lease_held(instance_id, root=root, ttl_s=ttl_s)
        if held2.get("held"):
            if int(held2.get("pid") or 0) == os.getpid():
                return renew_lease(
                    instance_id, root=root, owner=owner, purpose=purpose, ttl_s=ttl_s
                )
            return {"ok": False, "skipped": True, "reason": "lease_held", **held2}
        # Empty/corrupt/stale file — steal once only when read is empty/None.
        row = read_lease(instance_id, root=root)
        if row and _pid_alive(row.get("pid")) and _now() <= float(row.get("until_unix") or 0):
            return {"ok": False, "skipped": True, "reason": "lease_held", **row}
        try:
            path.unlink(missing_ok=True)  # type: ignore[call-arg]
        except TypeError:
            if path.is_file():
                path.unlink()
        except OSError:
            return {"ok": False, "skipped": True, "reason": "lease_busy"}
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps(payload).encode("utf-8"))
            finally:
                os.close(fd)
            return {"ok": True, **payload}
        except FileExistsError:
            return {"ok": False, "skipped": True, "reason": "lease_race"}


def renew_lease(
    instance_id: str,
    *,
    root: Path | None = None,
    owner: str | None = None,
    purpose: str | None = None,
    ttl_s: float = DEFAULT_TTL_S,
) -> dict[str, Any]:
    """Extend until_unix for the current PID holder."""
    root = ensure_data_layout(root)
    path = _lease_path(root, instance_id)
    row = read_lease(instance_id, root=root) or {}
    if row and int(row.get("pid") or 0) not in {0, os.getpid()}:
        return {"ok": False, "reason": "not_owner", "owner": row.get("owner")}
    payload = {
        "instance_id": instance_id,
        "owner": str(owner or row.get("owner") or "renew"),
        "purpose": purpose or row.get("purpose") or "renew",
        "pid": os.getpid(),
        "acquired_utc": row.get("acquired_utc")
        or datetime.now(timezone.utc).isoformat(),
        "renewed_utc": datetime.now(timezone.utc).isoformat(),
        "until_unix": _now() + float(ttl_s),
        "ttl_s": float(ttl_s),
    }
    try:
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **payload}


def reclaim_hung_lease(
    instance_id: str,
    *,
    root: Path | None = None,
    max_age_s: float | None = None,
    purposes: list[str] | None = None,
) -> dict[str, Any]:
    """Steal a pipeline lease that has been held too long without finishing.

    Beachball / dual-watchdog: a live PID can sit in schedule_retune for many
    minutes while the seat stays dark. Age is measured from until_unix − ttl.
    """
    root = ensure_data_layout(root)
    row = read_lease(instance_id, root=root)
    if not row:
        return {"ok": True, "reclaimed": False, "why": "none"}
    ttl = float(row.get("ttl_s") or DEFAULT_TTL_S)
    until = float(row.get("until_unix") or 0)
    acquired = until - ttl
    age = max(0.0, _now() - acquired) if until else 99999.0
    # 60s default — 150s left sibling seats dark across a full desk tick.
    cap = float(
        max_age_s
        if max_age_s is not None
        else (os.environ.get("OHUSH_PIPELINE_LEASE_HUNG_S") or 60.0)
    )
    purpose = str(row.get("purpose") or "")
    allow = purposes or [
        "schedule_retune",
        "schedule_open",
        "freeze_flap",
        "picture_frozen",
    ]
    purpose_hit = any(purpose.startswith(p) or purpose == p for p in allow)
    if age < cap or not purpose_hit:
        return {
            "ok": False,
            "reclaimed": False,
            "why": "not_hung",
            "age_s": round(age, 1),
            "cap_s": cap,
            "purpose": purpose or None,
            "pid": row.get("pid"),
        }
    path = _lease_path(root, instance_id)
    try:
        path.unlink(missing_ok=True)  # type: ignore[call-arg]
    except TypeError:
        if path.is_file():
            path.unlink()
    except OSError as exc:
        return {"ok": False, "reclaimed": False, "error": str(exc)}
    return {
        "ok": True,
        "reclaimed": True,
        "why": "hung_lease",
        "age_s": round(age, 1),
        "cap_s": cap,
        "purpose": purpose or None,
        "was_owner": row.get("owner"),
        "was_pid": row.get("pid"),
    }


def release_lease(
    instance_id: str, *, root: Path | None = None, owner: str | None = None
) -> dict[str, Any]:
    """Release only if this PID owns the lease (owner name is informational)."""
    root = ensure_data_layout(root)
    path = _lease_path(root, instance_id)
    row = read_lease(instance_id, root=root)
    if not row:
        return {"ok": True, "skipped": True, "reason": "none"}
    row_pid = int(row.get("pid") or 0)
    if row_pid and row_pid != os.getpid():
        return {
            "ok": False,
            "reason": "not_owner",
            "owner": row.get("owner"),
            "pid": row_pid,
        }
    # Owner name mismatch is fine when PID matches (desk/watchdog share name).
    del owner
    try:
        path.unlink(missing_ok=True)  # type: ignore[call-arg]
    except TypeError:
        if path.is_file():
            path.unlink()
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}
