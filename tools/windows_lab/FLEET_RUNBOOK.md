# Hush Fleet — Lab 1 runbook

## What runs on Lab 1

| Task | Cadence | Job |
|------|---------|-----|
| `OHushFleetAgent` | 1 min | Heartbeat → Firestore; pull/ack commands |
| `OHushFleetOrchestrator` | 2 min | Drift detect; enqueue fixes; escalate after 3 retries |
| Existing desk / run_due / farm_loop | as before | Local capture + overnight label |

## Identity & daypart

- `C:\OHushData\farm\node.json` — `machine_id`, roles (`orchestrator|capture|label`)
- `C:\OHushData\farm\daypart.json` — label window (default **02:00–06:00 ET**)

Labs with `label`: stop captures in the window and label until done or window ends.  
Capture-only Servers: ignore label window; stay on capture; Lab 1 remotes them via commands.

## Commands (Firebase `fleet_commands`)

`ping`, `ensure_tasks`, `fix_heartbeat`, `scan_and_fix`, `run_due`, `set_channel`, `stop_instance`, `capture_pause_on|off`

## Watch

- Local: `C:\OHushData\indexes\FLEET.md`, `fleet_heartbeat.json`
- Cloud: ohush.co `/fleet` (farm password) — machines, health, alerts
- Logs: `C:\OHushData\work\logs\fleet_agent.jsonl`, `fleet_orchestrator.jsonl`

## Manual

```powershell
python -m tools.windows_lab.fleet_agent whoami
python -m tools.windows_lab.fleet_agent tick
python -m tools.windows_lab.fleet_orchestrator tick
python -m tools.windows_lab farm schedule
```

## Green / yellow / red

- **green** — heartbeat fresh, streams ok  
- **yellow** — booth, RAM pressure, soft stream issues  
- **red** — dead/wrong/stale stream; orchestrator queues fix; pages only after retries fail
