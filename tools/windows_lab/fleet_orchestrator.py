"""Lab 1 fleet orchestrator — schedule health, drift, commands, escalate.

Runs on nodes with role ``orchestrator``. Talks to workers (including self)
only through ``fleet_commands`` so Lab 2 / Servers join the same path.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .fleet_cloud import (
    append_event,
    enqueue_command,
    list_heartbeats,
    list_machines,
    upsert_alert,
)
from .fleet_node import ensure_node, is_orchestrator, machine_id

# Heartbeat older than this ⇒ machine red / command ensure_tasks + page after retries.
STALE_HEARTBEAT_S = 180.0
# Local fix attempts before human page.
ESCALATE_AFTER_RETRIES = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _parse_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _age_s(utc_raw: Any) -> float | None:
    dt = _parse_utc(utc_raw)
    if not dt:
        return None
    return max(0.0, (_now() - dt).total_seconds())


def _orch_log(root: Path, row: dict[str, Any]) -> None:
    path = ensure_data_layout(root) / "work" / "logs" / "fleet_orchestrator.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _board(root: Path, text: str) -> Path:
    path = ensure_data_layout(root) / "indexes" / "FLEET.md"
    path.write_text(text, encoding="utf-8")
    return path


def _stream_problems(hb: dict[str, Any]) -> list[dict[str, Any]]:
    problems: list[dict[str, Any]] = []
    status = hb.get("stream_status") if isinstance(hb.get("stream_status"), dict) else {}
    fleet = status.get("fleet") if isinstance(status, dict) else None
    if isinstance(fleet, list):
        for row in fleet:
            if not isinstance(row, dict):
                continue
            rc = str(row.get("root_cause") or "").lower()
            if not rc or rc in {"ok", "healthy", "live", "recording", "none"}:
                continue
            if any(tok in rc for tok in ("dead", "down", "broken", "stale", "wrong", "spinner")):
                problems.append(
                    {
                        "instance_id": row.get("instance_id") or row.get("id"),
                        "root_cause": rc,
                        "channel_id": row.get("channel_id"),
                    }
                )
    return problems


def orchestrator_tick(root: Path | None = None, *, dry_run: bool = False) -> dict[str, Any]:
    root = ensure_data_layout(root)
    node = ensure_node(root)
    if not is_orchestrator(root):
        return {"ok": False, "skipped": True, "why": "not_orchestrator", "machine_id": node.get("machine_id")}

    self_id = machine_id(root)
    machines = list_machines(root=root)
    heartbeats = {str(h.get("machine_id") or h.get("id")): h for h in list_heartbeats(root=root)}

    # Always include self from local mirror if cloud empty (first ticks).
    if self_id not in heartbeats:
        local = ensure_data_layout(root) / "indexes" / "fleet_heartbeat.json"
        if local.is_file():
            try:
                heartbeats[self_id] = json.loads(local.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

    decisions: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []

    known_ids = {str(m.get("machine_id") or m.get("id")) for m in machines} | set(heartbeats.keys())
    if self_id:
        known_ids.add(self_id)

    for mid in sorted(known_ids):
        if not mid:
            continue
        hb = heartbeats.get(mid) or {}
        age = _age_s(hb.get("utc") or hb.get("last_seen_utc"))
        health = str(hb.get("health") or "unknown")
        mode = (hb.get("node_mode") or {}) if isinstance(hb.get("node_mode"), dict) else {}

        if age is None or age > STALE_HEARTBEAT_S:
            alert_key = "heartbeat_stale"
            detail = f"{mid} heartbeat age={age}s (limit {STALE_HEARTBEAT_S}s)"
            cmd = None
            if not dry_run:
                cmd = enqueue_command(
                    machine_id=mid,
                    verb="ensure_tasks",
                    why=detail,
                    dedupe_key=f"{mid}:ensure_tasks",
                    root=root,
                )
                commands.append(cmd)
                al = upsert_alert(
                    alert_key=alert_key,
                    machine_id=mid,
                    kind="heartbeat_stale",
                    detail=detail,
                    retries=1,
                    root=root,
                )
                alerts.append(al)
                if int(al.get("retries") or 0) >= ESCALATE_AFTER_RETRIES:
                    _escalate(mid, alert_key, detail, root=root)
                    upsert_alert(
                        alert_key=alert_key,
                        machine_id=mid,
                        kind="heartbeat_stale",
                        detail=detail,
                        escalate=True,
                        root=root,
                    )
            decisions.append(
                {
                    "machine_id": mid,
                    "decision": "stale_heartbeat",
                    "age_s": age,
                    "command": cmd,
                }
            )
            continue

        # Healthy enough — clear stale alert
        if not dry_run:
            upsert_alert(
                alert_key="heartbeat_stale",
                machine_id=mid,
                kind="heartbeat_stale",
                clear=True,
                root=root,
            )

        # Label window on this Lab: ensure capture is not forced on via pause confusion
        if mode.get("mode") == "overnight_label" and mode.get("do_record") is False:
            decisions.append({"machine_id": mid, "decision": "overnight_label_ok", "mode": mode.get("mode")})

        for prob in _stream_problems(hb):
            iid = str(prob.get("instance_id") or "")
            rc = str(prob.get("root_cause") or "")
            alert_key = f"stream_{iid}_{rc}"[:80]
            detail = f"{mid}/{iid} root_cause={rc}"
            cmd = None
            if not dry_run:
                cmd = enqueue_command(
                    machine_id=mid,
                    verb="fix_heartbeat",
                    args={"instance_id": iid},
                    why=detail,
                    dedupe_key=f"{mid}:fix:{iid}",
                    root=root,
                )
                commands.append(cmd)
                al = upsert_alert(
                    alert_key=alert_key,
                    machine_id=mid,
                    kind="stream_unhealthy",
                    detail=detail,
                    retries=1,
                    root=root,
                )
                alerts.append(al)
                if int(al.get("retries") or 0) >= ESCALATE_AFTER_RETRIES:
                    _escalate(mid, alert_key, detail, root=root)
            decisions.append(
                {
                    "machine_id": mid,
                    "decision": "fix_stream",
                    "instance_id": iid,
                    "root_cause": rc,
                    "health": health,
                    "command": cmd,
                }
            )

        if health == "red" and not _stream_problems(hb):
            detail = f"{mid} health=red"
            if not dry_run:
                cmd = enqueue_command(
                    machine_id=mid,
                    verb="scan_and_fix",
                    why=detail,
                    dedupe_key=f"{mid}:scan_and_fix",
                    root=root,
                )
                commands.append(cmd)
            decisions.append({"machine_id": mid, "decision": "scan_and_fix", "health": health})

    # Publish desired schedule slice for self (Lab 1) into Firestore board
    schedule_pub = _publish_schedule_board(root, dry_run=dry_run)

    lines = [
        "# Fleet orchestrator",
        "",
        f"utc: `{_now_iso()}`",
        f"self: `{self_id}`",
        f"machines: {len(known_ids)}",
        f"decisions: {len(decisions)}",
        f"commands: {len([c for c in commands if c])}",
        "",
        "## Decisions",
        "",
    ]
    for d in decisions[:40]:
        lines.append(f"- `{d.get('machine_id')}` — {d.get('decision')} {d.get('root_cause') or d.get('age_s') or ''}")
    board = _board(root, "\n".join(lines) + "\n")

    out = {
        "ok": True,
        "utc": _now_iso(),
        "machine_id": self_id,
        "machines": sorted(known_ids),
        "decisions": decisions,
        "commands": commands,
        "alerts": alerts,
        "schedule_pub": schedule_pub,
        "board": str(board),
        "dry_run": dry_run,
    }
    _orch_log(root, out)
    if not dry_run:
        append_event(
            {
                "kind": "orchestrator_tick",
                "machine_id": self_id,
                "decisions": len(decisions),
                "commands": len([c for c in commands if isinstance(c, dict) and c.get("ok")]),
            },
            root=root,
        )
    return out


def _escalate(mid: str, key: str, detail: str, *, root: Path) -> dict[str, Any]:
    try:
        from .notify import notify

        return notify(
            "fleet_escalate",
            detail=f"{mid} {key}: {detail}",
            dedupe_key=f"fleet:{mid}:{key}",
            root=root,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _publish_schedule_board(root: Path, *, dry_run: bool) -> dict[str, Any]:
    """Mirror local recording_schedule into fleet_schedule singleton."""
    path = ensure_data_layout(root) / "indexes" / "recording_schedule.json"
    if not path.is_file():
        return {"ok": False, "why": "no_local_schedule"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": str(exc)}
    if dry_run:
        return {"ok": True, "dry_run": True}
    try:
        from .fleet_cloud import SCHEDULE, firestore_client

        db = firestore_client(root)
        db.collection(SCHEDULE).document("current").set(
            {
                "updated_utc": _now_iso(),
                "publisher": machine_id(root),
                "schedule": raw,
            },
            merge=True,
        )
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def install_task(*, minutes: int = 2, root: Path | None = None) -> dict[str, Any]:
    """Register Windows Scheduled Task OHushFleetOrchestrator. No console window."""
    import os
    import subprocess

    from .config import farm_dir

    root = ensure_data_layout(root)
    farm = farm_dir(root)
    py = os.environ.get("OHUSH_PYTHON") or subprocess.check_output(
        ["where", "python"], text=True, timeout=10
    ).splitlines()[0].strip()
    wrapper = farm / "run_fleet_orchestrator.cmd"
    hidden = farm / "run_fleet_orchestrator_hidden.vbs"
    log = ensure_data_layout(root) / "work" / "logs" / "fleet_orchestrator_task.log"
    repo = Path(__file__).resolve().parents[2]
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'cd /d "{repo}"',
                f'"{py}" -m tools.windows_lab.fleet_orchestrator tick >> "{log}" 2>&1',
                "",
            ]
        ),
        encoding="utf-8",
    )
    hidden.write_text(
        "\r\n".join(
            [
                "' Hidden launcher - window style 0 (no console flash)",
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.Run "cmd /c ""{wrapper}""", 0, True',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    task_name = "OHushFleetOrchestrator"
    minutes = max(1, int(minutes))
    ps = f"""$ErrorActionPreference = "Stop"
$taskName = {json.dumps(task_name)}
$hidden = {json.dumps(str(hidden))}
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$hidden`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {minutes}) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Output "Registered $taskName (hidden via $hidden)"
"""
    create = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        creationflags=0x08000000 if os.name == "nt" else 0,
    )
    return {
        "ok": create.returncode == 0,
        "task": task_name,
        "wrapper": str(wrapper),
        "hidden": str(hidden),
        "stdout": (create.stdout or "").strip(),
        "stderr": (create.stderr or "").strip(),
        "returncode": create.returncode,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Hush fleet orchestrator (Lab 1)")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="One orchestrator pass")
    t.add_argument("--dry-run", action="store_true")
    ins = sub.add_parser("install-task", help="Register OHushFleetOrchestrator")
    ins.add_argument("--minutes", type=int, default=2)
    args = p.parse_args(argv)
    if args.cmd == "install-task":
        print(json.dumps(install_task(minutes=args.minutes), indent=2))
        return 0
    out = orchestrator_tick(dry_run=bool(args.dry_run))
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("ok") or out.get("skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
