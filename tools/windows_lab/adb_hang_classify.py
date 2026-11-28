"""Atomic ADB hang attribution for dump_dead / guide_open failures.

Every dump circuit open and every guide-open blocked by dump must emit
``adb_hang_classified`` with a forced enum class. HUSH pages that class
(or ``guide_open_failed_unattributed`` if the receipt is missing).

Classes:
  device_offline | adb_contended | emulator_wedged | host_ram_starved
  | uiautomator_hang | unknown
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

HANG_CLASSES = frozenset(
    {
        "device_offline",
        "adb_contended",
        "emulator_wedged",
        "host_ram_starved",
        "uiautomator_hang",
        "unknown",
    }
)

RAM_STARVE_GB = float(os.environ.get("OHUSH_ADB_HANG_RAM_GB") or 2.0)
CONTEND_WINDOW_S = float(os.environ.get("OHUSH_ADB_CONTEND_WINDOW_S") or 20.0)
RECEIPT_NAME = "adb_hang_receipts.jsonl"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_open_id() -> str:
    return f"open_{uuid.uuid4().hex[:12]}"


def _emit(
    event: str,
    *,
    instance_id: str | None = None,
    ok: bool | None = None,
    detail: str = "",
    extra: dict[str, Any] | None = None,
    root: Path | None = None,
) -> None:
    try:
        from .farm_ops import emit

        emit(
            event,
            detail=detail or event,
            instance_id=instance_id,
            ok=ok,
            extra=extra,
            root=root,
        )
    except Exception:  # noqa: BLE001
        pass


def _append_receipt(row: dict[str, Any], root: Path) -> Path:
    path = root / "indexes" / RECEIPT_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")
    return path


def probe_adb_devices(
    instance: dict[str, Any],
    *,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Fast ``adb devices`` + get-state for this serial (must not hang long)."""
    serial = str(instance.get("adb_serial") or "")
    out: dict[str, Any] = {
        "serial": serial,
        "devices_raw": "",
        "state": None,
        "listed": False,
        "offline": None,
        "error": None,
        "probe_ms": None,
    }
    t0 = time.time()
    try:
        from .instances import adb

        code, text = adb(instance, ["devices"], timeout=timeout)
        out["devices_raw"] = (text or "")[:500]
        out["devices_rc"] = code
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        for ln in lines[1:]:
            parts = ln.split()
            if len(parts) >= 2 and parts[0] == serial:
                out["listed"] = True
                out["state"] = parts[1]
                out["offline"] = parts[1] != "device"
                break
        if serial and not out["listed"]:
            out["offline"] = True
            out["state"] = "missing"
        # get-state (short)
        try:
            code2, text2 = adb(
                instance, ["-s", serial, "get-state"], timeout=min(6.0, timeout)
            )
            st = (text2 or "").strip().splitlines()[-1] if text2 else ""
            if st:
                out["get_state"] = st
                out["offline"] = st != "device"
                out["state"] = st
        except Exception as exc:  # noqa: BLE001
            out["get_state_error"] = str(exc)[:120]
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:200]
        out["offline"] = True
    out["probe_ms"] = int((time.time() - t0) * 1000)
    return out


def probe_emulator_health(instance: dict[str, Any]) -> dict[str, Any]:
    """HD-Player CPU / Responding for this BlueStacks window."""
    title = str(instance.get("window_title") or "")
    engine = str(instance.get("engine") or instance.get("id") or "")
    out: dict[str, Any] = {
        "engine": engine,
        "window_title": title,
        "pids": [],
        "cpu_pct": None,
        "responding": None,
        "error": None,
    }
    try:
        # Prefer CIM query by MainWindowTitle when known.
        ps = (
            "$p = Get-CimInstance Win32_Process -Filter \"Name='HD-Player.exe'\" -ErrorAction SilentlyContinue; "
            "foreach ($x in $p) { "
            "  $cpu = (Get-Process -Id $x.ProcessId -ErrorAction SilentlyContinue); "
            "  if ($null -eq $cpu) { continue }; "
            "  [PSCustomObject]@{pid=$x.ProcessId; cpu=$cpu.CPU; responding=$cpu.Responding; "
            "    title=$cpu.MainWindowTitle; ws=$cpu.WorkingSet64} "
            "} | ConvertTo-Json -Compress"
        )
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=12,
            errors="ignore",
        )
        data = json.loads(raw) if raw.strip() else []
        if isinstance(data, dict):
            data = [data]
        rows = []
        for row in data or []:
            wt = str(row.get("title") or "")
            # Match exact title or default first player (empty title sometimes).
            if title and title.lower() in wt.lower():
                rows.append(row)
            elif not title and engine.lower() in str(row).lower():
                rows.append(row)
        if not rows and data:
            # Fall back: all HD-Players summarized.
            rows = list(data)
        out["pids"] = [int(r.get("pid")) for r in rows if r.get("pid")]
        if rows:
            # Responding false on any match ⇒ wedged.
            resp = [bool(r.get("responding")) for r in rows]
            out["responding"] = all(resp) if resp else None
            cpus = [float(r.get("cpu") or 0) for r in rows]
            out["cpu_pct"] = round(max(cpus), 1) if cpus else None
            out["titles"] = [str(r.get("title") or "") for r in rows][:4]
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:200]
    return out


def probe_contention(
    instance_id: str,
    *,
    root: Path | None = None,
    window_s: float | None = None,
) -> dict[str, Any]:
    """Recent dump callers on this instance ⇒ ADB contention signal."""
    root = ensure_data_layout(root)
    window_s = float(window_s if window_s is not None else CONTEND_WINDOW_S)
    cutoff = time.time() - window_s
    callers: dict[str, int] = {}
    events = 0
    try:
        from .farm_ops import run_log_path

        path = run_log_path(root)
        if not path.is_file():
            return {"contended": False, "callers": {}, "events": 0, "window_s": window_s}
        data = path.read_bytes()
        if len(data) > 1_500_000:
            data = data[-1_500_000:]
        for ln in data.decode("utf-8", errors="replace").splitlines():
            try:
                o = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if str(o.get("instance_id") or "") not in {instance_id, instance_id.replace("player ", "Nougat32")}:
                # Also match engine id when callers use Nougat32.
                iid = str(o.get("instance_id") or "")
                if iid not in {instance_id} and not (
                    instance_id in ("Nougat32", "player 0") and iid in ("Nougat32", "player 0")
                ):
                    if not (
                        instance_id in ("Nougat32_1", "player 1")
                        and iid in ("Nougat32_1", "player 1")
                    ):
                        continue
            ev = str(o.get("event") or "")
            if not ev.startswith("ui_dump"):
                continue
            try:
                ts = datetime.fromisoformat(str(o.get("utc")).replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            if ts < cutoff:
                continue
            events += 1
            caller = str((o.get("extra") or {}).get("caller") or o.get("detail") or ev)
            callers[caller] = callers.get(caller, 0) + 1
    except Exception as exc:  # noqa: BLE001
        return {
            "contended": False,
            "callers": {},
            "events": 0,
            "window_s": window_s,
            "error": str(exc)[:120],
        }
    distinct = len(callers)
    contended = events >= 4 and distinct >= 2
    return {
        "contended": contended,
        "callers": callers,
        "events": events,
        "distinct_callers": distinct,
        "window_s": window_s,
    }


def probe_host_ram() -> dict[str, Any]:
    try:
        from .farm_resources import memory_snapshot

        mem = memory_snapshot()
        return {
            "avail_gb": mem.get("avail_gb"),
            "load_pct": mem.get("load_pct"),
            "allow_record": mem.get("allow_record"),
            "starved": float(mem.get("avail_gb") or 99) < RAM_STARVE_GB,
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120], "starved": False}


def probe_locks_booth(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    out: dict[str, Any] = {"lock": None, "booth": None}
    try:
        from .locks import get_lock

        out["lock"] = get_lock("streamers", instance_id, root=root)
    except Exception as exc:  # noqa: BLE001
        out["lock_error"] = str(exc)[:80]
    try:
        from .capture_pause import is_paused

        out["booth"] = is_paused(root=root)
    except Exception as exc:  # noqa: BLE001
        out["booth_error"] = str(exc)[:80]
    return out


def classify_adb_hang(
    *,
    dump_reason: str | None = None,
    dump_error: str | None = None,
    adb: dict[str, Any] | None = None,
    emu: dict[str, Any] | None = None,
    contend: dict[str, Any] | None = None,
    ram: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Forced enum from probes + dump reason. Priority order is intentional."""
    adb = adb or {}
    emu = emu or {}
    contend = contend or {}
    ram = ram or {}
    blob = f"{dump_reason or ''} {dump_error or ''} {adb.get('state') or ''}".lower()

    if adb.get("offline") is True or adb.get("state") in {"offline", "missing"}:
        return {"class": "device_offline", "why": f"adb_state={adb.get('state')}"}
    if "device offline" in blob or "not found" in blob or "no devices" in blob:
        return {"class": "device_offline", "why": "error_blob_offline"}

    if ram.get("starved"):
        return {
            "class": "host_ram_starved",
            "why": f"avail_gb={ram.get('avail_gb')}<{RAM_STARVE_GB}",
        }

    if contend.get("contended"):
        return {
            "class": "adb_contended",
            "why": f"events={contend.get('events')} callers={contend.get('distinct_callers')}",
        }

    if emu.get("responding") is False:
        return {"class": "emulator_wedged", "why": "hd_player_not_responding"}
    # High accumulated CPU alone is weak; only with timeout.
    if "timeout" in blob and emu.get("pids") and emu.get("responding") is False:
        return {"class": "emulator_wedged", "why": "timeout+not_responding"}

    if "timeout" in blob or dump_reason == "timeout":
        # Device listed as device, no contention, dump timed out → uiautomator hang.
        if adb.get("state") == "device" or adb.get("offline") is False:
            return {"class": "uiautomator_hang", "why": "dump_timeout_while_device"}
        return {"class": "uiautomator_hang", "why": "dump_timeout"}

    if dump_reason in {"empty_hierarchy", "null_root", "dump_failed", "unknown"}:
        if adb.get("state") == "device":
            return {
                "class": "uiautomator_hang",
                "why": f"dump_reason={dump_reason}_while_device",
            }

    # Probe itself failed hard.
    if adb.get("error") and adb.get("offline") is not False:
        return {"class": "unknown", "why": f"probe_error:{adb.get('error')}"}

    return {"class": "unknown", "why": f"unclassified:{dump_reason}"}


def build_hang_receipt(
    instance: dict[str, Any] | str,
    *,
    root: Path | None = None,
    dump_reason: str | None = None,
    dump_error: str | None = None,
    open_id: str | None = None,
    caller: str | None = None,
    dump_timing: dict[str, Any] | None = None,
    circuit: dict[str, Any] | None = None,
    run_probes: bool = True,
) -> dict[str, Any]:
    """Probe + classify + emit ``adb_hang_classified``. Always returns a receipt."""
    root = ensure_data_layout(root)
    if isinstance(instance, str):
        from .instances import get_instance

        inst = get_instance(instance, root)
        iid = instance
    else:
        inst = instance
        iid = str(inst.get("id") or inst.get("engine") or "unknown")

    open_id = open_id or new_open_id()
    probes: dict[str, Any] = {}
    if run_probes:
        probes["adb"] = probe_adb_devices(inst)
        probes["emu"] = probe_emulator_health(inst)
        probes["contend"] = probe_contention(iid, root=root)
        # Also contend under player label aliases.
        if iid == "Nougat32":
            c2 = probe_contention("player 0", root=root)
            if int(c2.get("events") or 0) > int(probes["contend"].get("events") or 0):
                probes["contend"] = c2
        elif iid == "Nougat32_1":
            c2 = probe_contention("player 1", root=root)
            if int(c2.get("events") or 0) > int(probes["contend"].get("events") or 0):
                probes["contend"] = c2
        probes["ram"] = probe_host_ram()
        probes["locks"] = probe_locks_booth(iid, root=root)

    decision = classify_adb_hang(
        dump_reason=dump_reason,
        dump_error=dump_error,
        adb=probes.get("adb"),
        emu=probes.get("emu"),
        contend=probes.get("contend"),
        ram=probes.get("ram"),
    )
    hang_class = str(decision.get("class") or "unknown")
    if hang_class not in HANG_CLASSES:
        hang_class = "unknown"

    # Annotate whether this dump fought a live capture (makes SMS/logs obvious).
    clash_note = None
    live_capture = False
    lock_sid = None
    lock_jid = None
    try:
        lock_blob = (probes.get("locks") or {}).get("lock") or {}
        lock_sid = str(lock_blob.get("session_id") or "") or None
        lock_jid = str(lock_blob.get("job_id") or "") or None
        live_capture = bool(lock_sid) and not str(lock_sid).startswith("starting_")
        if live_capture and caller:
            clash_note = (
                f"CLASH DUMP_DURING_LIVE_CAPTURE: caller={caller} dumped {iid} "
                f"while capture {lock_sid} job={lock_jid} held the lock "
                f"(class={hang_class})"
            )
    except Exception:
        pass

    receipt = {
        "utc": _now_iso(),
        "open_id": open_id,
        "instance_id": iid,
        "class": hang_class,
        "why": decision.get("why"),
        "dump_reason": dump_reason,
        "dump_error": (dump_error or "")[:300],
        "caller": caller,
        "dump_timing": dump_timing,
        "circuit": circuit,
        "probes": probes,
        "attributed": True,
        "live_capture_lock": live_capture,
        "lock_session_id": lock_sid,
        "lock_job_id": lock_jid,
        "clash_note": clash_note,
    }
    _append_receipt(receipt, root)
    _emit(
        "adb_hang_classified",
        instance_id=iid,
        ok=False,
        detail=(
            (clash_note + " | ") if clash_note else ""
        )
        + f"{hang_class}:{decision.get('why')}",
        extra={
            "open_id": open_id,
            "class": hang_class,
            "why": decision.get("why"),
            "dump_reason": dump_reason,
            "dump_error": (dump_error or "")[:200],
            "caller": caller,
            "adb_state": (probes.get("adb") or {}).get("state"),
            "ram_avail_gb": (probes.get("ram") or {}).get("avail_gb"),
            "contend_events": (probes.get("contend") or {}).get("events"),
            "emu_responding": (probes.get("emu") or {}).get("responding"),
            "circuit": circuit,
            "dump_timing": dump_timing,
            "live_capture_lock": live_capture,
            "lock_session_id": lock_sid,
            "lock_job_id": lock_jid,
            "clash_note": clash_note,
        },
        root=root,
    )
    if clash_note:
        try:
            from .fleet_clash import log_clash

            log_clash(
                "DUMP_DURING_LIVE_CAPTURE",
                detail=clash_note,
                instance_id=iid,
                job_id=lock_jid,
                session_id=lock_sid,
                extra={
                    "caller": caller,
                    "hang_class": hang_class,
                    "open_id": open_id,
                    "dump_reason": dump_reason,
                },
                root=root,
            )
        except Exception:
            pass
    return receipt


def page_hang_class(
    receipt: dict[str, Any],
    *,
    root: Path | None = None,
    context: str = "",
) -> dict[str, Any] | None:
    """Notify HUSH with the hang class (not bare guide_open_failed alone)."""
    root = ensure_data_layout(root)
    hang_class = str(receipt.get("class") or "unknown")
    iid = str(receipt.get("instance_id") or "")
    open_id = str(receipt.get("open_id") or "")
    # Soft classes spam email during healthy fullscreen capture — log only.
    if hang_class in {
        "adb_contended",
        "empty_hierarchy",
        "soft_empty",
        "dump_flake",
        "unknown",
    }:
        _emit(
            "adb_hang_classified",
            instance_id=iid,
            ok=True,
            detail=f"skip_page soft_hang:{hang_class}",
            extra={
                "skipped": True,
                "hang_class": hang_class,
                "open_id": open_id,
                "caller": receipt.get("caller"),
            },
            root=root,
        )
        return {"ok": True, "skipped": True, "reason": f"soft_hang:{hang_class}"}
    if receipt.get("lock_session_id") and hang_class in {
        "adb_contended",
        "uiautomator_hang",
    }:
        return {"ok": True, "skipped": True, "reason": "live_lock_soft_hang"}
    clash = str(receipt.get("clash_note") or "").strip()
    detail = (
        (clash + " | ") if clash else ""
    ) + (
        f"adb_hang_classified:{hang_class} on {iid} "
        f"why={receipt.get('why')} open_id={open_id} "
        f"caller={receipt.get('caller')} "
        f"live_lock={receipt.get('lock_session_id') or 'none'} "
        f"dump={receipt.get('dump_reason')} {context}"
    ).strip()
    try:
        from .notify import notify

        # Coalesce by instance+class — open_id in detail only (was paging every dump).
        return notify(
            "adb_hang_classified",
            detail=detail,
            dedupe_key=f"{iid}:{hang_class}",
            root=root,
        )
    except Exception as exc:  # noqa: BLE001
        _emit(
            "adb_hang_notify_error",
            instance_id=iid,
            ok=False,
            detail=str(exc),
            root=root,
        )
        return {"ok": False, "error": str(exc)}

def ensure_attributed_or_page_unattributed(
    *,
    receipt: dict[str, Any] | None,
    instance_id: str,
    open_id: str | None = None,
    root: Path | None = None,
    context: str = "",
) -> dict[str, Any]:
    """If no hang receipt, page ``guide_open_failed_unattributed``."""
    root = ensure_data_layout(root)
    if receipt and receipt.get("attributed") and receipt.get("class") in HANG_CLASSES:
        return {"ok": True, "receipt": receipt, "unattributed": False}
    detail = (
        f"guide_open_failed_unattributed on {instance_id} "
        f"open_id={open_id or '—'} {context} — missing adb_hang_classified receipt"
    ).strip()
    n = None
    try:
        from .notify import notify

        n = notify(
            "guide_open_failed_unattributed",
            detail=detail,
            dedupe_key=f"unattr:{instance_id}",
            root=root,
        )
    except Exception as exc:  # noqa: BLE001
        n = {"ok": False, "error": str(exc)}
    _emit(
        "guide_open_failed_unattributed",
        instance_id=instance_id,
        ok=False,
        detail=detail,
        extra={"open_id": open_id, "notify": n},
        root=root,
    )
    return {"ok": False, "unattributed": True, "notify": n, "receipt": receipt}
