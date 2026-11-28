"""Common-sense capture hygiene: one holder, cloud creds, end-of-take finalize.

Complements ``chunk_ship`` (mid-take durable copy). Desk ticks and session
start call into this so a long sports night does not depend on luck.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(event: str, **kwargs: Any) -> None:
    try:
        from .farm_ops import emit

        emit(event, **kwargs)
    except Exception:
        pass


def _notify(event: str, *, detail: str, dedupe_key: str, root: Path | None = None) -> None:
    try:
        from .notify import notify

        notify(event, detail=detail, dedupe_key=dedupe_key, root=root)
    except Exception:
        pass


def _sa_key_path() -> Path | None:
    for env in ("OHUSH_GCP_SA_JSON", "GOOGLE_APPLICATION_CREDENTIALS"):
        raw = (os.environ.get(env) or "").strip()
        if raw and Path(raw).is_file():
            return Path(raw)
    # Conventional lab locations (never commit keys).
    for cand in (
        Path(r"C:\OHushData\farm\gcp_sa.json"),
        Path(r"C:\OHushData\farm\service_account.json"),
    ):
        if cand.is_file():
            return cand
    return None


def claim_session_start(
    instance_id: str,
    *,
    root: Path | None = None,
    allow_starting_lock: bool = True,
) -> dict[str, Any]:
    """Refuse a new session start when the seat already has tape or a starter.

    Returns {ok: True} when a start is allowed, else ok=False with reason.
    """
    from .config import ensure_data_layout
    from .locks import get_lock

    root = ensure_data_layout(root)
    iid = str(instance_id or "")
    if not iid:
        return {"ok": False, "error": "no_instance_id"}
    lock = get_lock("streamers", iid, root=root)
    sid = str((lock or {}).get("session_id") or "")
    if sid and not sid.startswith("starting_"):
        # Live named/filler tape already owns the box.
        try:
            from .farm_loop import lock_audio_still_capturing

            if lock_audio_still_capturing(lock, root).get("capturing"):
                return {
                    "ok": False,
                    "error": "already_capturing",
                    "session_id": sid,
                    "lock": lock,
                }
        except Exception:
            return {
                "ok": False,
                "error": "already_locked",
                "session_id": sid,
                "lock": lock,
            }
    if sid.startswith("starting_") and not allow_starting_lock:
        return {
            "ok": False,
            "error": "starting_lock_held",
            "session_id": sid,
            "lock": lock,
        }
    already = [
        p
        for p in list_session_start_procs()
        if str(p.get("instance_id") or "") == iid
    ]
    if already:
        return {
            "ok": False,
            "error": "session_start_already_running",
            "procs": already[:4],
            "instance_id": iid,
        }
    return {"ok": True, "instance_id": iid, "session_id": sid or None}


def list_session_start_procs() -> list[dict[str, Any]]:
    """Running ``session start`` processes with parsed --instance."""
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'session start' } | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            errors="ignore",
            timeout=30,
        ).strip()
    except Exception:
        return []
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    out: list[dict[str, Any]] = []
    for row in data:
        cmd = str(row.get("CommandLine") or "")
        pid = int(row.get("ProcessId") or 0)
        m = re.search(r"--instance(?:\s+|=)([^\s]+)", cmd)
        iid = m.group(1).strip().strip("\"'") if m else ""
        ch = ""
        mc = re.search(r"--channel(?:\s+|=)([^\s]+)", cmd)
        if mc:
            ch = mc.group(1).strip().strip("\"'")
        out.append({"pid": pid, "instance_id": iid, "channel": ch, "cmd": cmd[:240]})
    return out


def find_duplicate_session_starts(
    *,
    root: Path | None = None,
    instance_id: str | None = None,
) -> dict[str, Any]:
    """More than one ``session start`` for the same box, or orphans vs lock holder."""
    from .config import ensure_data_layout
    from .locks import get_lock

    root = ensure_data_layout(root)
    procs = list_session_start_procs()
    by_iid: dict[str, list[dict[str, Any]]] = {}
    for p in procs:
        iid = str(p.get("instance_id") or "") or "_unknown"
        if instance_id and iid != str(instance_id):
            continue
        by_iid.setdefault(iid, []).append(p)

    issues: list[dict[str, Any]] = []
    for iid, rows in by_iid.items():
        lock = get_lock("streamers", iid, root=root) if iid != "_unknown" else None
        holder = int((lock or {}).get("holder_pid") or 0) or None
        pids = [int(r["pid"]) for r in rows]
        # Multiple session starts for one box.
        if len(rows) > 1:
            issues.append(
                {
                    "instance_id": iid,
                    "why": "multiple_session_starts",
                    "pids": pids,
                    "holder_pid": holder,
                    "rows": rows,
                }
            )
        sid = str((lock or {}).get("session_id") or "")
        # Parent pre-claim / child boot: holder may be parent while child runs.
        if (
            lock
            and holder
            and holder not in pids
            and rows
            and not sid.startswith("starting_")
        ):
            issues.append(
                {
                    "instance_id": iid,
                    "why": "session_start_not_holder",
                    "pids": pids,
                    "holder_pid": holder,
                    "rows": rows,
                }
            )
        # Orphan: session start with no lock at all.
        # Grace: a brand-new Popen may race reclaim for a few seconds.
        if rows and not lock:
            issues.append(
                {
                    "instance_id": iid,
                    "why": "session_start_no_lock",
                    "pids": pids,
                    "holder_pid": None,
                    "rows": rows,
                }
            )
    return {
        "ok": not issues,
        "checked_utc": _now(),
        "procs": procs,
        "issues": issues,
    }


def reclaim_orphan_session_starts(
    *,
    root: Path | None = None,
    kill: bool = True,
) -> dict[str, Any]:
    """Kill ``session start`` PIDs that are not the live lock holder for that box."""
    from .config import ensure_data_layout
    from .locks import get_lock

    root = ensure_data_layout(root)
    scan = find_duplicate_session_starts(root=root)
    killed: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for issue in scan.get("issues") or []:
        iid = str(issue.get("instance_id") or "")
        holder = issue.get("holder_pid")
        why = str(issue.get("why") or "")
        for row in issue.get("rows") or []:
            pid = int(row.get("pid") or 0)
            if not pid:
                continue
            # Never kill the live holder.
            if holder and pid == int(holder):
                kept.append({"pid": pid, "instance_id": iid, "reason": "lock_holder"})
                continue
            # Kill extras / no-lock orphans / not-holder.
            if why in {
                "multiple_session_starts",
                "session_start_no_lock",
                "session_start_not_holder",
            }:
                if kill:
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/F"],
                            check=False,
                            capture_output=True,
                            text=True,
                            timeout=15,
                        )
                        killed.append({"pid": pid, "instance_id": iid, "why": why})
                        _emit(
                            "orphan_session_killed",
                            detail=f"{iid} pid={pid} {why}",
                            instance_id=iid or None,
                            ok=True,
                            root=root,
                        )
                    except Exception as exc:  # noqa: BLE001
                        killed.append(
                            {"pid": pid, "instance_id": iid, "why": why, "error": str(exc)}
                        )
                else:
                    killed.append({"pid": pid, "instance_id": iid, "why": why, "dry_run": True})
    out = {
        "ok": True,
        "checked_utc": _now(),
        "scan": scan,
        "killed": killed,
        "kept": kept,
    }
    if killed:
        _emit(
            "duplicate_session_reclaimed",
            detail=f"killed={len(killed)}",
            ok=True,
            extra={"killed": killed},
            root=root,
        )
    return out


def refuse_duplicate_start(
    instance_id: str,
    *,
    root: Path | None = None,
    self_pid: int | None = None,
) -> str | None:
    """Return a refuse reason if another alive lock holder owns this box.

    Do not scan ``session start`` process lists here — on Windows the starting
    process can see itself (or a venv trampoline PID) and false-busy. Orphans
    are reclaimed by ``reclaim_orphan_session_starts`` on the desk tick.
    """
    from .config import ensure_data_layout
    from .locks import get_lock
    from .live_capture_guards import _holder_alive

    root = ensure_data_layout(root)
    self_pid = int(self_pid or os.getpid())
    lock = get_lock("streamers", instance_id, root=root)
    if lock and _holder_alive(lock) is True:
        sid = str(lock.get("session_id") or "")
        holder = int(lock.get("holder_pid") or 0)
        # starting_onair_*: child session start upgrades via acquire(); a second
        # parent pre-claim is refused by locks.acquire. Allow this PID through
        # when it is the holder (child after update_holder_pid) or when the
        # holder is a different live PID (child upgrades past parent claim).
        if sid.startswith("starting_onair_"):
            return None
        if holder and holder != self_pid:
            return f"resource_busy:holder_pid={holder}:session={lock.get('session_id')}"
    return None


def check_cloud_creds(*, root: Path | None = None, page: bool = True) -> dict[str, Any]:
    """Non-interactive cloud auth health for mid-take ship."""
    from .config import ensure_data_layout
    from .chunk_ship import BUCKET, PROJECT, _gcloud, _run_gcloud

    root = ensure_data_layout(root)
    sa = _sa_key_path()
    out: dict[str, Any] = {
        "ok": False,
        "checked_utc": _now(),
        "bucket": BUCKET,
        "project": PROJECT,
        "sa_key": str(sa) if sa else None,
        "gcloud": None,
        "mode": "sa" if sa else "user_adc",
    }
    try:
        out["gcloud"] = str(_gcloud())
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"gcloud_missing:{exc}"
        if page:
            _notify(
                "upload_failed",
                detail=f"cloud_creds: gcloud missing ({exc})",
                dedupe_key="cloud_creds",
                root=root,
            )
        return out

    env_extra = {}
    if sa:
        env_extra["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"] = str(sa)
        env_extra["GOOGLE_APPLICATION_CREDENTIALS"] = str(sa)

    # Cheap auth probe — list bucket prefix (or print-identity-token / projects describe).
    try:
        # Patch env for this process so subsequent chunk_ship calls see SA too.
        for k, v in env_extra.items():
            os.environ[k] = v
        cp = _run_gcloud(
            [
                "storage",
                "ls",
                f"gs://{BUCKET}/windows_lab/",
                f"--project={PROJECT}",
            ],
            timeout=60.0,
        )
        if cp.returncode == 0:
            out["ok"] = True
            out["detail"] = "storage_ls_ok"
            return out
        err = (cp.stderr or cp.stdout or f"rc={cp.returncode}").strip()[:400]
        out["error"] = err
        out["detail"] = "storage_ls_failed"
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:400]
        out["detail"] = "probe_exception"

    if page:
        hint = (
            f"set OHUSH_GCP_SA_JSON to a service-account key (found={bool(sa)}); "
            "user gcloud auth login is not durable for overnight capture"
        )
        _notify(
            "upload_failed",
            detail=f"cloud_creds_stale: {out.get('error')} — {hint}",
            dedupe_key="cloud_creds",
            root=root,
        )
        _emit("cloud_creds_stale", detail=str(out.get("error") or ""), ok=False, root=root)
    return out


def finalize_session_take(
    session_dir: Path | str,
    *,
    root: Path | None = None,
    import_to_farm: bool = True,
    ship_background: bool = False,
) -> dict[str, Any]:
    """End-of-take: finish shipping chunks, then inspect + optional farm import.

    Mid-take ship remains the durable path; this catches stragglers and promotes
    the take for labeling — it does not replace chunk_ship.
    """
    from .config import ensure_data_layout
    from .chunk_ship import ship_pending
    from .schedule_audit import inspect_session

    root = ensure_data_layout(root)
    session_dir = Path(session_dir)
    sid = session_dir.name
    out: dict[str, Any] = {
        "ok": True,
        "session_id": sid,
        "session_dir": str(session_dir),
        "checked_utc": _now(),
    }

    # Creds first — ship will no-op usefully if dead, but we want one clear signal.
    creds = check_cloud_creds(root=root, page=True)
    out["creds"] = {"ok": creds.get("ok"), "mode": creds.get("mode"), "error": creds.get("error")}

    ship = ship_pending(session_dir, background=bool(ship_background), limit=64)
    out["ship"] = ship

    try:
        inspect = inspect_session(sid, root=root)
    except Exception as exc:  # noqa: BLE001
        inspect = {"ok": False, "error": str(exc)}
    out["inspect"] = {
        k: inspect.get(k)
        for k in ("ok", "verdict", "issues", "still_count", "audio_seconds", "error")
        if inspect.get(k) is not None
    }

    if import_to_farm:
        try:
            from .farm_import import import_session

            imported = import_session(session_dir, root=root)
            out["import"] = {
                k: imported.get(k)
                for k in (
                    "ok",
                    "skipped",
                    "take_name",
                    "take_dir",
                    "error",
                    "reason",
                    "prepare",
                )
                if imported.get(k) is not None
            }
            # Direct streamers takes (no authorized_sources hop) still need a
            # manifest so overnight prepared_sessions can see them.
            take_dir = Path(str((imported or {}).get("take_dir") or session_dir))
            if take_dir.is_dir() and (take_dir / "audio.wav").is_file():
                if not (take_dir / "label_manifest.json").is_file():
                    from .farm_archive import prepare_take

                    out["prepare"] = prepare_take(
                        take_dir, delete_video=False, purge_stills=False
                    )
        except Exception as exc:  # noqa: BLE001
            out["import"] = {"ok": False, "error": str(exc)[:300]}

    verdict = str((out.get("inspect") or {}).get("verdict") or "")
    if verdict in {"healthy_complete", "healthy_live", "thin_complete"} or (
        (out.get("inspect") or {}).get("ok") and (out.get("ship") or {}).get("ok")
    ):
        try:
            from .notify import notify

            notify(
                "capture_healthy_complete",
                detail=f"{sid} finalize ship_pending={len((ship or {}).get('queued') or [])} verdict={verdict}",
                dedupe_key=sid,
                root=root,
            )
        except Exception:
            pass

    _emit(
        "session_finalize",
        detail=f"{sid} verdict={verdict}",
        session_id=sid,
        ok=bool(out.get("ok")),
        extra={
            "ship_queued": (ship or {}).get("queued"),
            "import": out.get("import"),
            "inspect": out.get("inspect"),
        },
        root=root,
    )
    # Stamp meta
    meta_path = session_dir / "meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["finalize"] = {
                "utc": _now(),
                "ship_queued": (ship or {}).get("queued"),
                "inspect_verdict": verdict or None,
                "import_ok": (out.get("import") or {}).get("ok"),
                "creds_ok": creds.get("ok"),
            }
            meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
    return out


def hygiene_tick(*, root: Path | None = None) -> dict[str, Any]:
    """Desk minute: creds + duplicate procs + orphan reclaim + chunk ship + disk."""
    from .config import ensure_data_layout
    from .chunk_ship import ship_live_locks

    root = ensure_data_layout(root)
    creds = check_cloud_creds(root=root, page=True)
    orphans = reclaim_orphan_session_starts(root=root, kill=True)
    ship = ship_live_locks(root=root, background=True)
    out = {
        "ok": bool(creds.get("ok")) and bool(orphans.get("ok") is not False),
        "checked_utc": _now(),
        "creds": {"ok": creds.get("ok"), "mode": creds.get("mode"), "error": creds.get("error")},
        "orphans": {
            "killed": orphans.get("killed"),
            "issues": (orphans.get("scan") or {}).get("issues"),
        },
        "ship": {
            "pending_total": ship.get("pending_total"),
            "disk": ship.get("disk"),
        },
    }
    path = root / "indexes" / "CAPTURE_HYGIENE.json"
    try:
        path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    except Exception:
        pass
    return out
