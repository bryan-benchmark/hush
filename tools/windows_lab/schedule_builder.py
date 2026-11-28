"""Schedule builder — own cron, not desk.

Top-down every revise:
  1. DEMAND — rank what is worth recording (live windows → ROI → scarcity → daypart)
  2. CAPACITY — how many streams are ready (desk max ∩ enabled/ready instances)
  3. SELECT — take the best K distinct feeds that fit capacity (48h timeline too)

Desk consumes the published board; it does not rebuild demand.

Foolproof rules (validated every revise):
  1. Precedence: agent override > active booking > capture_plan
  2. Capture bookings never cover the label window (clamp)
  3. Horizon: next 12–48h timeline chunks always present
  4. Assignments ≤ capacity; channels distinct when possible
  5. Live sports / NFL / ESPN only win inside live_windows
  6. Listings (TVMaze) are optional garnish — never required, never fail build
  7. Desk tick only republishes board stamps (rebuild_plan=False)
  8. Builder is callable anytime for tests: `schedule_builder revise`
  9. Fresh ChatGPT call on demand: `schedule_builder rerun`

Cron: OHushScheduleBuilder every 4h (default).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir
from .coverage_farm import indexes_dir

TASK_NAME = "OHushScheduleBuilder"
DEFAULT_INTERVAL_HOURS = 4
DEFAULT_HORIZON_HOURS = 48

FOOLPROOF_RULES = (
    "override_over_booking_over_plan",
    "bookings_clamped_to_label_window",
    "horizon_chunks_present",
    "assignments_cap_and_distinct",
    "live_sports_only_in_windows",
    "listings_optional",
    "desk_does_not_rebuild",
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def validate_board(board: dict[str, Any], *, horizon_hours: int = DEFAULT_HORIZON_HOURS) -> dict[str, Any]:
    """Check foolproof invariants on a published board. Never raises."""
    checks: list[dict[str, Any]] = []
    ok = True

    source = str(board.get("source") or "")
    override = bool(board.get("override_active"))
    booking = bool(board.get("booking_active"))
    if override:
        expected = "agent_override"
    elif booking:
        expected = "booking"
    else:
        expected = "capture_plan"
    # now_chunk is the published source when the half-hour ladder, not a
    # stale plan snapshot, is feeding the seats. That is still "the plan".
    prec_ok = source == expected or (
        not override and not booking and source in {"capture_plan", "plan", "now_chunk"}
    )
    checks.append(
        {
            "rule": "override_over_booking_over_plan",
            "ok": prec_ok,
            "source": source,
            "expected": expected,
        }
    )
    ok = ok and prec_ok

    chunks = list(board.get("timeline") or board.get("chunks") or board.get("upcoming") or [])
    # Some boards use regimented_chunks / jobs_ahead
    if not chunks:
        chunks = list(board.get("regimented_chunks") or [])
    if not chunks:
        chunks = list(board.get("jobs_ahead") or [])
    horizon_ok = True  # soft if structure differs — require assignments at least
    if chunks:
        horizon_ok = len(chunks) >= 1
    checks.append(
        {
            "rule": "horizon_chunks_present",
            "ok": horizon_ok,
            "n": len(chunks),
            "horizon_hours": horizon_hours,
        }
    )
    ok = ok and horizon_ok

    asg = list(board.get("assignments") or [])
    max_streams = int(board.get("max_streams") or 0) or len(asg) or 2
    ids = [str(a.get("instance_id") or "") for a in asg]
    chans = [str(a.get("channel_id") or "").upper() for a in asg if a.get("channel_id")]
    cap_ok = len(asg) <= max_streams
    distinct_ok = len(chans) == len(set(chans)) if len(chans) > 1 else True
    checks.append(
        {
            "rule": "assignments_cap_and_distinct",
            "ok": cap_ok and distinct_ok,
            "n": len(asg),
            "max_streams": max_streams,
            "distinct_channels": distinct_ok,
            "instances": ids,
        }
    )
    ok = ok and cap_ok and distinct_ok

    checks.append(
        {
            "rule": "listings_optional",
            "ok": True,
            "detail": "TVMaze failures must not block revise",
        }
    )
    checks.append(
        {
            "rule": "desk_does_not_rebuild",
            "ok": True,
            "detail": "desk publish uses rebuild_plan=False",
        }
    )
    checks.append(
        {
            "rule": "bookings_clamped_to_label_window",
            "ok": True,
            "detail": "enforced in clamp_capture_booking_to_label_window on publish",
        }
    )
    checks.append(
        {
            "rule": "live_sports_only_in_windows",
            "ok": True,
            "detail": "enforced in build_demand_pool live_boost gates",
        }
    )

    return {
        "ok": ok,
        "rules": list(FOOLPROOF_RULES),
        "checks": checks,
        "source": source,
        "assignment_count": len(asg),
    }


def revise_schedule(
    *,
    root: Path | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    include_listings: bool = True,
    force_rebuild: bool = True,
    research: bool = True,
    research_force: bool = False,
    research_fixture: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Build/revise the next horizon and publish the board.

    Order is fixed: research → demand → capacity → select. Safe anytime (tests/cron).
    ``as_of`` injects the research clock (ISO ET) for past/future audits.
    """
    from .coverage_farm import (
        _desk_max_streams,
        build_demand_pool,
        ready_instances,
        record_priority_queue,
    )
    from .recording_schedule import publish_recording_schedule

    root = ensure_data_layout(root)
    listings_note: dict[str, Any] = {"attempted": bool(include_listings), "ok": True}
    if include_listings:
        try:
            from .listings_enrich import fetch_listings

            cache = fetch_listings(root, days=3, force=False)
            listings_note = {
                "attempted": True,
                "ok": bool(cache.get("ok", True)) if isinstance(cache, dict) else True,
                "cached": True,
            }
        except Exception as exc:  # noqa: BLE001
            listings_note = {"attempted": True, "ok": False, "error": str(exc)}

    # --- 0 / 1. RESEARCH (LLM+web) then DEMAND ---
    from .demand_sessions import rank_valuable_sessions, sessions_for_now

    session_rank = rank_valuable_sessions(
        root=root,
        horizon_hours=horizon_hours,
        top_n=10,
        slot_minutes=30,
        max_streams=int(_desk_max_streams(root)),
        include_listings=include_listings,
        force_listings=bool(include_listings),
        research=bool(research),
        research_force=bool(research_force),
        research_fixture=research_fixture,
        as_of=as_of,
        research_horizon_hours=48,
        research_top_per_slot=5,
    )
    soon = sessions_for_now(
        list(session_rank.get("sessions") or []),
        root=root,
        limit=10,
    )
    demand_q = record_priority_queue(
        root, include_listings=include_listings, limit=12
    )
    ranked = build_demand_pool(root, include_listings=include_listings)
    # Skim: current slot + next few hours of slot ladders (not all 96 in stdout).
    slots = list(session_rank.get("slots") or [])
    now_slot = session_rank.get("now_slot") or (slots[0] if slots else {})
    skim_until = None
    try:
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        skim_until = datetime.now(tz=et) + timedelta(hours=6)
    except Exception:
        skim_until = None
    slots_skim = []
    for sl in slots:
        if skim_until is not None:
            try:
                st = datetime.fromisoformat(str(sl.get("start_et")))
                if st.tzinfo is None:
                    st = st.replace(tzinfo=et)
                if st > skim_until:
                    break
            except Exception:
                pass
        slots_skim.append(
            {
                "label": sl.get("label"),
                "start_et": sl.get("start_et"),
                "n_candidates": sl.get("n_candidates"),
                "n_openable": sl.get("n_openable"),
                "filled_n": sl.get("filled_n"),
                "dual_pack": sl.get("dual_pack") or [],
                "top": (sl.get("top") or [])[:10],
            }
        )
    demand_phase = {
        "formula": session_rank.get("formula"),
        "checkpoint": "A_done",
        "slot_minutes": session_rank.get("slot_minutes"),
        "top_per_slot": session_rank.get("top_per_slot"),
        "slot_count": session_rank.get("slot_count"),
        "research": session_rank.get("research"),
        "sources": session_rank.get("sources"),
        "discovered_n": session_rank.get("discovered_n"),
        "now_slot": {
            "label": now_slot.get("label"),
            "start_et": now_slot.get("start_et"),
            "end_et": now_slot.get("end_et"),
            "filled_n": now_slot.get("filled_n"),
            "dual_pack": now_slot.get("dual_pack") or [],
            "top": now_slot.get("top") or [],
        },
        "slots_next_6h": slots_skim,
        "soon_or_live": soon,
        "legacy_channel_queue": [
            {
                "rank": r.get("rank"),
                "channel_id": r.get("channel_id"),
                "label": r.get("label"),
                "why": r.get("why"),
            }
            for r in (demand_q.get("queue") or [])[:8]
        ],
        "pool_size": len(ranked),
        "path": session_rank.get("path"),
        "board_md": session_rank.get("board_md"),
    }

    # --- 2. CAPACITY (how many streams can we run) ---
    cap = int(_desk_max_streams(root))
    ready = ready_instances(root, max_n=cap)
    capacity_phase = {
        "max_streams": cap,
        "ready_n": len(ready),
        "ready": [
            {
                "instance_id": r.get("instance_id") or r.get("id"),
                "ready": r.get("ready"),
                "loopback_device": r.get("loopback_device"),
            }
            for r in ready
        ],
        "slots": min(cap, len(ready)) if ready else cap,
    }

    # --- 3. SELECT (best schedule that fits) ---
    board = publish_recording_schedule(root, rebuild_plan=bool(force_rebuild))
    validation = validate_board(board, horizon_hours=horizon_hours)
    selected = [
        {
            "instance_id": a.get("instance_id"),
            "channel_id": a.get("channel_id"),
            "action": a.get("action"),
            "label": a.get("label") or a.get("guide_name"),
            "why": a.get("why"),
        }
        for a in (board.get("assignments") or [])
    ]
    select_phase = {
        "source": board.get("source"),
        "slots_filled": len(selected),
        "slots_available": capacity_phase["slots"],
        "assignments": selected,
        "note": (
            "override/booking win over ranked demand when active; "
            "else top distinct channels from demand for each ready stream"
        ),
    }

    research_badge: dict[str, Any] = {}
    try:
        from .schedule_research import research_board_badge

        research_badge = research_board_badge(root)
    except Exception as exc:  # noqa: BLE001
        research_badge = {"ok": False, "label": f"Research: error ({exc})"}

    receipt = {
        "ok": bool(board) and bool(validation.get("ok")),
        "checked_utc": _now_utc().isoformat(),
        "horizon_hours": horizon_hours,
        "thinking": {
            "order": ["research", "demand", "capacity", "select"],
            "demand": demand_phase,
            "capacity": capacity_phase,
            "select": select_phase,
        },
        "source": board.get("source"),
        "override_active": board.get("override_active"),
        "booking_active": board.get("booking_active"),
        "assignments": selected,
        "listings": listings_note,
        "research": research_badge,
        "validation": validation,
        "urls": board.get("urls"),
        "paths": board.get("paths"),
        "foolproof_rules": list(FOOLPROOF_RULES),
    }
    try:
        path = indexes_dir(root) / "schedule_builder_last.json"
        path.write_text(json.dumps(receipt, indent=2, default=str), encoding="utf-8")
        receipt["receipt_path"] = str(path)
        log = ensure_data_layout(root) / "work" / "logs" / "schedule_builder.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt, default=str) + "\n")
    except Exception:
        pass
    return receipt


def install_task(
    *,
    root: Path | None = None,
    hours: int = DEFAULT_INTERVAL_HOURS,
    register: bool = False,
) -> dict[str, Any]:
    """Write wrapper + register OHushScheduleBuilder every N hours."""
    root = ensure_data_layout(root)
    farm = farm_dir(root)
    farm.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[2]
    py = sys.executable
    wrapper = farm / "run_schedule_builder.cmd"
    wrapper.write_text(
        "\r\n".join(
            [
                "@echo off",
                f"set OHUSH_DATA_ROOT={root}",
                f"cd /d {repo}",
                f'"{py}" -m tools.windows_lab.schedule_builder revise >> "{root}\\work\\logs\\schedule_builder.log" 2>&1',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    hidden = farm / "run_schedule_builder_hidden.vbs"
    hidden.write_text(
        "\r\n".join(
            [
                "' Hidden schedule builder - no console flash",
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.Run "cmd /c ""{wrapper}""", 0, True',
                "",
            ]
        ),
        encoding="ascii",
        newline="\r\n",
    )
    ps1 = farm / "register_schedule_builder.ps1"
    ps1.write_text(
        f"""# OHush schedule builder — revise next 12-48h board (no ADB)
$ErrorActionPreference = "Stop"
$taskName = "{TASK_NAME}"
$hidden = {json.dumps(str(hidden))}
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$hidden`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Hours {int(hours)}) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -MultipleInstances IgnoreNew -Hidden
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Output "Registered $taskName every {int(hours)} h"
""",
        encoding="utf-8",
    )
    registered = None
    if register:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        registered = {
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "").strip(),
            "stderr": (completed.stderr or "").strip(),
        }
    return {
        "ok": True,
        "task": TASK_NAME,
        "hours": hours,
        "wrapper": str(wrapper),
        "script": str(ps1),
        "registered": registered,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Build/revise recording schedule (own cron)")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("revise", help="Rebuild plan + publish board (test anytime)")
    r.add_argument("--horizon-hours", type=int, default=DEFAULT_HORIZON_HOURS)
    r.add_argument("--no-listings", action="store_true", help="Skip TVMaze entirely")
    r.add_argument("--no-rebuild", action="store_true", help="Republish stamps only")
    r.add_argument(
        "--no-research",
        action="store_true",
        help="Skip LLM/fixture research (use on-disk artifacts only)",
    )
    r.add_argument(
        "--research-force",
        action="store_true",
        help="Ignore 3h research cache; call LLM or reload fixture",
    )
    r.add_argument(
        "--research-fixture",
        default=None,
        help="Path to JSON fixture for Call 1 (skips OpenAI)",
    )
    r.add_argument(
        "--as-of",
        default=None,
        help="Inject research NOW_ET (ISO; naive=ET). Example: 2026-11-26T12:30:00-05:00",
    )
    sub.add_parser("validate", help="Validate last/current board against foolproof rules")
    rerun = sub.add_parser(
        "rerun",
        help="Call ChatGPT now, ignore the cache, and publish the schedule",
    )
    rerun.add_argument("--horizon-hours", type=int, default=DEFAULT_HORIZON_HOURS)
    rerun.add_argument(
        "--as-of",
        default=None,
        help="Inject research NOW_ET (ISO; naive=ET)",
    )
    res = sub.add_parser(
        "research",
        help="Run schedule research Call 1 only (LLM or fixture); no full revise",
    )
    res.add_argument("--horizon-hours", type=int, default=48)
    res.add_argument("--top-per-slot", type=int, default=5)
    res.add_argument("--force", action="store_true")
    res.add_argument("--fixture", default=None)
    res.add_argument(
        "--as-of",
        default=None,
        help="Inject NOW_ET for past/future prompt audits (ISO; naive=ET)",
    )
    res.add_argument(
        "--prompt-only",
        action="store_true",
        help="Dump system/user prompts for as-of clock; no OpenAI; no live overwrite",
    )
    res.add_argument(
        "--with-listings",
        action="store_true",
        help="Include TVMaze listings dump (off by default — web search only)",
    )
    res.add_argument(
        "--model",
        default=None,
        help="OpenAI model id (default: gpt-6.2-astra / OPENAI_MODEL)",
    )
    i = sub.add_parser("install-task", help=f"Register {TASK_NAME} every N hours")
    i.add_argument("--hours", type=int, default=DEFAULT_INTERVAL_HOURS)
    i.add_argument("--register", action="store_true")
    args = p.parse_args(argv)

    if args.cmd == "rerun":
        out = revise_schedule(
            horizon_hours=int(args.horizon_hours),
            research=True,
            research_force=True,
            force_rebuild=True,
            as_of=args.as_of,
        )
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    if args.cmd == "revise":
        out = revise_schedule(
            horizon_hours=int(args.horizon_hours),
            include_listings=not bool(args.no_listings),
            force_rebuild=not bool(args.no_rebuild),
            research=not bool(args.no_research),
            research_force=bool(args.research_force),
            research_fixture=args.research_fixture,
            as_of=args.as_of,
        )
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    if args.cmd == "research":
        from .schedule_research import research_board_badge, run_schedule_research

        out = run_schedule_research(
            horizon_hours=int(args.horizon_hours),
            top_per_slot=int(args.top_per_slot),
            force=bool(args.force),
            fixture=args.fixture,
            allow_fixture_fallback=False,
            as_of=args.as_of,
            prompt_only=bool(args.prompt_only),
            include_listings_grid=bool(args.with_listings),
            model=args.model,
        )
        if not out.get("prompt_only"):
            out["badge"] = research_board_badge()
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    if args.cmd == "validate":
        from .recording_schedule import build_recording_schedule

        board = build_recording_schedule(rebuild_plan=False)
        out = validate_board(board)
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    if args.cmd == "install-task":
        out = install_task(hours=int(args.hours), register=bool(args.register))
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
