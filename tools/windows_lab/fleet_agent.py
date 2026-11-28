"""1-minute fleet agent — every Hush PC runs this.

Publishes heartbeat to Firestore, mirrors locally, pulls commands for this
machine_id. Lab 1 also runs the orchestrator role later; the agent path is
identical on Servers.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir
from .fleet_cloud import (
    ack_command,
    append_event,
    publish_heartbeat,
    pull_pending_commands,
    write_local_heartbeat_mirror,
)
from .fleet_node import ensure_node, machine_id
from .fleet_snapshot import collect_node_snapshot, snapshot_health


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _agent_log(root: Path, row: dict[str, Any]) -> None:
    path = ensure_data_layout(root) / "work" / "logs" / "fleet_agent.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def execute_node_command(cmd: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Map fleet command verbs onto existing local atoms (expand over time)."""
    root = ensure_data_layout(root)
    verb = str(cmd.get("verb") or cmd.get("action") or "").strip().lower()
    if not verb:
        return {"ok": False, "error": "missing_verb"}

    if verb in {"noop", "ping"}:
        return {"ok": True, "verb": verb, "utc": _now()}

    if verb == "publish_heartbeat":
        snap = collect_node_snapshot(root)
        write_local_heartbeat_mirror(snap, root)
        pub = publish_heartbeat(snap, root=root)
        return {"ok": bool(pub.get("ok")), "verb": verb, "publish": pub}

    if verb == "ensure_tasks":
        from .ohush_tasks import ensure_ohush_tasks_enabled

        return {"ok": True, "verb": verb, "tasks": ensure_ohush_tasks_enabled(root=root)}

    if verb == "capture_pause_off":
        from .capture_pause import set_paused

        return {"ok": True, "verb": verb, "pause": set_paused(False, root=root)}

    if verb in {"capture_pause_on", "stop_new_captures"}:
        from .capture_pause import set_paused

        why = str((cmd.get("args") or {}).get("why") or cmd.get("why") or "fleet_command")
        return {
            "ok": True,
            "verb": verb,
            "pause": set_paused(True, why=why, booth=False, root=root),
        }

    if verb == "fix_heartbeat":
        from .heartbeat_fix import fix_instance_if_failing

        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        iid = str(args.get("instance_id") or "").strip()
        if not iid:
            return {"ok": False, "verb": verb, "error": "instance_id_required"}
        return {"ok": True, "verb": verb, "fix": fix_instance_if_failing(iid, root=root)}

    if verb == "scan_and_fix":
        from .heartbeat_fix import scan_and_fix

        return {"ok": True, "verb": verb, "scan": scan_and_fix(root=root)}

    if verb == "run_due":
        from .scheduler import run_due

        return {"ok": True, "verb": verb, "run_due": run_due(root=root)}

    if verb == "stop_instance":
        from .instances import stop_bluestacks

        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        iid = str(args.get("instance_id") or "").strip()
        if not iid:
            return {"ok": False, "verb": verb, "error": "instance_id_required"}
        return {"ok": True, "verb": verb, "stop": stop_bluestacks(iid, hard=True)}

    if verb == "set_channel":
        # Prefer existing guide/nav open; orchestrator supplies channel_id + instance.
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        iid = str(args.get("instance_id") or "").strip()
        channel_id = str(args.get("channel_id") or args.get("channel") or "").strip()
        if not iid or not channel_id:
            return {"ok": False, "verb": verb, "error": "instance_id_and_channel_id_required"}
        try:
            from .fleet_pipeline import open_channel

            opened = open_channel(channel_id, instance_id=iid, root=root)
            return {"ok": bool(opened.get("ok")), "verb": verb, "open": opened}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "verb": verb, "error": str(exc)}

    if verb == "pipeline_capture":
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        from .fleet_pipeline import capture_minutes

        return {
            "ok": True,
            "verb": verb,
            "capture": capture_minutes(
                str(args.get("channel_id") or args.get("channel") or ""),
                minutes=float(args.get("minutes") or 5),
                instance_id=str(args.get("instance_id") or "Nougat32"),
                root=root,
            ),
        }

    if verb == "pipeline_analyze":
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        from .fleet_pipeline import analyze_on_lab1

        return {
            "ok": True,
            "verb": verb,
            "analyze": analyze_on_lab1(
                str(args.get("session_dir") or ""),
                capture_machine_id=args.get("capture_machine_id"),
                channel_id=args.get("channel_id"),
                capture_minutes=args.get("minutes"),
                root=root,
            ),
        }

    if verb == "pipeline_rehearse":
        args = cmd.get("args") if isinstance(cmd.get("args"), dict) else {}
        from .fleet_pipeline import run_rehearsal

        chans = args.get("channels") or ["CNN_US", "FOX_NEWS_US"]
        if isinstance(chans, str):
            chans = [c.strip() for c in chans.split(",") if c.strip()]
        return {
            "ok": True,
            "verb": verb,
            "rehearsal": run_rehearsal(
                list(chans),
                minutes=float(args.get("minutes") or 5),
                instance_id=str(args.get("instance_id") or "Nougat32"),
                root=root,
            ),
        }

    # Unknown verbs stay queued-safe: report unsupported, do not thrash.
    return {"ok": False, "error": f"unsupported_verb:{verb}", "verb": verb}


def agent_tick(
    root: Path | None = None,
    *,
    deep_probe: bool = False,
    skip_cloud: bool = False,
) -> dict[str, Any]:
    root = ensure_data_layout(root)
    node = ensure_node(root)
    mid = str(node.get("machine_id"))
    snap = collect_node_snapshot(root, deep_probe=deep_probe)
    local_path = write_local_heartbeat_mirror(snap, root)
    health = snapshot_health(snap)

    pub: dict[str, Any] = {"ok": False, "skipped": True}
    if not skip_cloud:
        pub = publish_heartbeat(snap, root=root)

    acks: list[dict[str, Any]] = []
    if not skip_cloud and pub.get("ok"):
        for cmd in pull_pending_commands(mid, root=root):
            cid = str(cmd.get("id") or "")
            try:
                result = execute_node_command(cmd, root=root)
                status = "done" if result.get("ok") else "failed"
                acks.append(ack_command(cid, status=status, result=result, root=root))
            except Exception as exc:  # noqa: BLE001
                acks.append(
                    ack_command(
                        cid,
                        status="failed",
                        result={"ok": False, "error": str(exc)},
                        root=root,
                    )
                )

    out = {
        "ok": bool(pub.get("ok") or skip_cloud),
        "utc": _now(),
        "machine_id": mid,
        "health": health,
        "local_mirror": str(local_path),
        "publish": pub,
        "commands_acked": acks,
        "roles": node.get("roles"),
    }
    _agent_log(root, out)
    if pub.get("ok"):
        append_event(
            {
                "kind": "agent_tick",
                "machine_id": mid,
                "health": health,
                "ok": True,
            },
            root=root,
        )
    return out


def install_task(*, minutes: int = 1, root: Path | None = None) -> dict[str, Any]:
    """Register Windows Scheduled Task OHushFleetAgent. No console window."""
    root = ensure_data_layout(root)
    farm = farm_dir(root)
    py = os.environ.get("OHUSH_PYTHON") or subprocess.check_output(
        ["where", "python"], text=True, timeout=10
    ).splitlines()[0].strip()
    wrapper = farm / "run_fleet_agent.cmd"
    hidden = farm / "run_fleet_agent_hidden.vbs"
    log = ensure_data_layout(root) / "work" / "logs" / "fleet_agent_task.log"
    repo = Path(__file__).resolve().parents[2]
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'cd /d "{repo}"',
                f'"{py}" -m tools.windows_lab.fleet_agent tick >> "{log}" 2>&1',
                "",
            ]
        ),
        encoding="utf-8",
    )
    # Window style 0. A direct .cmd action opens a console on every tick.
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
    task_name = "OHushFleetAgent"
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
    p = argparse.ArgumentParser(description="Hush fleet agent (1-min heartbeat)")
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("tick", help="One agent pass")
    t.add_argument("--deep-probe", action="store_true")
    t.add_argument("--skip-cloud", action="store_true")
    t.add_argument("--json", action="store_true")

    sub.add_parser("snapshot", help="Print local snapshot only")
    sub.add_parser("whoami", help="Print node.json identity")
    ins = sub.add_parser("install-task", help="Register OHushFleetAgent every minute")
    ins.add_argument("--minutes", type=int, default=1)

    args = p.parse_args(argv)
    if args.cmd == "whoami":
        print(json.dumps(ensure_node(), indent=2))
        return 0
    if args.cmd == "snapshot":
        snap = collect_node_snapshot()
        print(json.dumps(snap, indent=2))
        return 0
    if args.cmd == "install-task":
        print(json.dumps(install_task(minutes=args.minutes), indent=2))
        return 0
    out = agent_tick(deep_probe=bool(args.deep_probe), skip_cloud=bool(args.skip_cloud))
    print(json.dumps(out, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
