"""What heartbeat/recover should re-open: the schedule + coverage hierarchy.

Recovery used to ignore the plan and dump every dead stream on Atlanta ABC/WSB.
This module answers: *what would we schedule right now?* — then open that.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

# Slots that mean "put a broadcast local on" (US * SECTION) — NOT national news nav.
_LOCAL_FILL_SLOTS = frozenset({"main_linear"})
# During live sports windows, prefer game-carrying nets over ABC daytime filler.
_LIVE_NET_ORDER = ("FOX", "CBS", "NBC", "ABC")
_FILLER_ON_AIR = frozenset({"", "ON_AIR_CONTINUE", "ON_AIR"})
_NEWS_NAV_ROTATION = ("FOX_NEWS_US", "CNN_US")
_PLAN_MAX_AGE = timedelta(hours=6)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception:
        return None


def _is_filler_channel(channel_id: str | None) -> bool:
    cid = str(channel_id or "").strip().upper()
    return (not cid) or cid in _FILLER_ON_AIR or cid.startswith("ON_AIR")


def _job_for_lock(instance_id: str, root: Path | None) -> dict[str, Any] | None:
    try:
        from .locks import get_lock
        from .scheduler import load_jobs

        lock = get_lock("streamers", instance_id, root=root)
        if not lock:
            return None
        jid = lock.get("job_id")
        if not jid:
            return None
        data = load_jobs(root)
        return next(
            (j for j in (data.get("jobs") or []) if str(j.get("job_id")) == str(jid)),
            None,
        )
    except Exception:
        return None


def _due_or_active_jobs(root: Path | None, *, instance_id: str) -> list[dict[str, Any]]:
    """Scheduled / due / running jobs that should own the picture now."""
    try:
        from .scheduler import load_jobs
    except Exception:
        return []
    now = _now()
    out: list[dict[str, Any]] = []
    for job in load_jobs(root).get("jobs") or []:
        status = str(job.get("status") or "")
        if status not in {"scheduled", "due", "running", "live", "starting", "started"}:
            continue
        if _is_filler_channel(str(job.get("channel_id") or job.get("shortcut_id") or "")):
            continue
        start = _parse_utc(str(job.get("start_utc") or ""))
        if start is None:
            continue
        # Own the window from 15m before start through end (+minutes).
        mins = float(job.get("minutes") or 120.0)
        window_start = start - timedelta(minutes=15)
        window_end = start + timedelta(minutes=mins + 15)
        if not (window_start <= now <= window_end):
            continue
        iid = str(job.get("instance_id") or "")
        # Prefer jobs assigned to this instance; allow unassigned / same-fleet steal.
        if iid and iid != instance_id:
            # Other instance's live job — still useful as *what content* to open
            # when this clone is the free filler that should match hierarchy.
            pass
        out.append(job)
    out.sort(
        key=lambda j: (
            0 if str(j.get("instance_id") or "") == instance_id else 1,
            0 if str(j.get("status")) in {"running", "live", "due"} else 1,
            abs((_parse_utc(str(j.get("start_utc"))) or now) - now).total_seconds(),
        )
    )
    return out


def _plan_assignment_for(
    instance_id: str, root: Path | None
) -> dict[str, Any] | None:
    """Fresh recording_schedule / capture_plan assignment (agent ask / top-K)."""
    import json

    # Prefer always-on board (includes agent override).
    try:
        from .recording_schedule import schedule_path

        sched_path = schedule_path(root)
        if sched_path.is_file():
            board = json.loads(sched_path.read_text(encoding="utf-8"))
            built = _parse_utc(str(board.get("built_utc") or ""))
            if built is not None and (_now() - built) <= _PLAN_MAX_AGE:
                for row in board.get("assignments") or []:
                    if str(row.get("instance_id") or "") != instance_id:
                        continue
                    cid = str(row.get("channel_id") or "").strip()
                    if not cid or _is_filler_channel(cid):
                        continue
                    if row.get("any_us_local") and not row.get("nav_route") and not row.get(
                        "search_query"
                    ):
                        continue
                    return row
    except Exception:
        pass
    try:
        from .coverage_farm import capture_plan_path
    except Exception:
        return None
    path = capture_plan_path(root)
    if not path.is_file():
        return None
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    built = _parse_utc(str(plan.get("built_utc") or ""))
    if built is None or (_now() - built) > _PLAN_MAX_AGE:
        return None
    for row in plan.get("assignments") or []:
        if str(row.get("instance_id") or "") != instance_id:
            continue
        cid = str(row.get("channel_id") or "").strip()
        if not cid or _is_filler_channel(cid):
            continue
        # Local flagship seeds still open via local path — not a named nav ask.
        if row.get("any_us_local") and not row.get("nav_route") and not row.get("search_query"):
            continue
        return row
    return None


def _target_from_named(
    *,
    kind: str,
    why: str,
    channel_id: str | None = None,
    shortcut_id: str | None = None,
    nav_route: str | None = None,
    open_via: str | None = None,
    search_query: str | None = None,
    label: str | None = None,
    job: dict[str, Any] | None = None,
    slot: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "kind": kind,
        "channel_id": channel_id,
        "shortcut_id": shortcut_id or channel_id,
        "search_query": search_query,
        "open_via": open_via or ("nav" if nav_route else ("search" if search_query else None)),
        "nav_route": nav_route,
        "job_id": (job or {}).get("job_id"),
        "label": label or channel_id or shortcut_id,
        "slot": slot,
        "why": why,
        "job": job
        or {
            "channel_id": channel_id,
            "shortcut_id": shortcut_id or channel_id,
            "nav_route": nav_route,
            "open_via": open_via or ("nav" if nav_route else None),
            "guide": {"search_query": search_query} if search_query else None,
            "label": label or channel_id,
        },
    }


def _news_nav_for_instance(instance_id: str) -> str:
    key = str(instance_id or "")
    idx = 0
    if key.endswith("_1") or "1" in key[-2:]:
        idx = 1
    return _NEWS_NAV_ROTATION[idx % len(_NEWS_NAV_ROTATION)]


def _board_assignment_for(
    instance_id: str, root: Path | None
) -> dict[str, Any] | None:
    """Live recording_schedule row — includes local flagships (board contract)."""
    import json

    try:
        from .recording_schedule import schedule_path

        sched_path = schedule_path(root)
        if not sched_path.is_file():
            return None
        board = json.loads(sched_path.read_text(encoding="utf-8"))
        built = _parse_utc(str(board.get("built_utc") or ""))
        if built is not None and (_now() - built) > _PLAN_MAX_AGE:
            return None
        for row in board.get("assignments") or []:
            if str(row.get("instance_id") or "") != instance_id:
                continue
            cid = str(row.get("channel_id") or "").strip()
            if not cid or _is_filler_channel(cid):
                continue
            return dict(row)
    except Exception:
        return None
    return None


def resolve_recovery_target(
    instance_id: str,
    *,
    job: dict[str, Any] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Pick the schedule/hierarchy target for a dead or stuck stream.

    Priority:
      1. Recording board assignment (channel contract — locals included)
      2. Named lock/job channel matching the board (or no board)
      3. Due/active scheduled job in its time window
      4. Fresh capture_plan assignment (top-K ask)
      5. main_news / entertainment fill → national nav or search — never WAGA
      6. Sports live-preempt → game-carrying local net
      7. main_linear fill → distinct DMA local via pick_filler
    """
    root = ensure_data_layout(root)
    job = dict(job or {})
    if not job:
        locked = _job_for_lock(instance_id, root)
        if locked:
            job = dict(locked)

    board_row = _board_assignment_for(instance_id, root)
    board_cid = str((board_row or {}).get("channel_id") or "").strip().upper()

    # Board is the contract. Prefer it over competing due jobs (ESPN vs ABC).
    if board_row:
        local = board_row.get("local") if isinstance(board_row.get("local"), dict) else {}
        return _target_from_named(
            kind="plan_assignment",
            why="recording_schedule_board",
            channel_id=str(board_row.get("channel_id") or "") or None,
            shortcut_id=str(
                board_row.get("shortcut_id") or board_row.get("channel_id") or ""
            )
            or None,
            nav_route=str(board_row.get("nav_route") or "") or None,
            open_via=str(board_row.get("open_via") or "") or None,
            search_query=str(board_row.get("search_query") or "") or None,
            label=str(board_row.get("label") or board_row.get("guide_name") or "")
            or None,
            slot=str(board_row.get("slot") or "") or None,
            job={
                **board_row,
                "local": local,
                "open_command": board_row.get("open_command"),
                "any_us_local": board_row.get("any_us_local"),
            },
        )

    for blob in (job,):
        cid = str(blob.get("channel_id") or "")
        sid = str(blob.get("shortcut_id") or "")
        if not _is_filler_channel(cid) or (sid and not _is_filler_channel(sid)):
            if board_cid and cid.upper() != board_cid and sid.upper() != board_cid:
                break
            return {
                "ok": True,
                "kind": "scheduled_job",
                "channel_id": cid or None,
                "shortcut_id": sid or None,
                "search_query": ((blob.get("guide") or {}).get("search_query")),
                "open_via": blob.get("open_via"),
                "nav_route": blob.get("nav_route"),
                "job_id": blob.get("job_id"),
                "label": blob.get("label") or cid or sid,
                "why": "lock_or_passed_job",
                "job": blob,
            }

    due = _due_or_active_jobs(root, instance_id=instance_id)
    if due:
        j = due[0]
        return {
            "ok": True,
            "kind": "scheduled_job",
            "channel_id": j.get("channel_id"),
            "shortcut_id": j.get("shortcut_id"),
            "search_query": ((j.get("guide") or {}).get("search_query")),
            "open_via": j.get("open_via"),
            "nav_route": j.get("nav_route"),
            "job_id": j.get("job_id"),
            "label": j.get("label") or j.get("channel_id"),
            "why": "due_or_active_schedule",
            "job": j,
        }

    plan_row = _plan_assignment_for(instance_id, root)
    if plan_row:
        return _target_from_named(
            kind="plan_assignment",
            why="capture_plan_assignment",
            channel_id=str(plan_row.get("channel_id") or "") or None,
            shortcut_id=str(plan_row.get("shortcut_id") or plan_row.get("channel_id") or "")
            or None,
            nav_route=str(plan_row.get("nav_route") or "") or None,
            open_via=str(plan_row.get("open_via") or "") or None,
            search_query=str(plan_row.get("search_query") or "") or None,
            label=str(plan_row.get("label") or plan_row.get("guide_name") or "") or None,
            slot=str(plan_row.get("slot") or "") or None,
        )

    hier: dict[str, Any] = {}
    try:
        from .coverage_farm import hierarchy_snapshot

        hier = hierarchy_snapshot()
    except Exception as exc:  # noqa: BLE001
        hier = {"error": str(exc)}

    live = bool(hier.get("live_preempt"))
    live_kind = str(hier.get("live_kind") or ("sports" if live else ""))
    fill = list(hier.get("fill_order") or ["main_linear"])
    top_slot = str(fill[0] if fill else "main_linear")

    # National news / entertainment — never Atlanta FOX local.
    if top_slot == "main_news" or (live and live_kind == "entertainment"):
        if live and live_kind == "entertainment":
            return _target_from_named(
                kind="nav_fill",
                why="hierarchy_live_entertainment",
                channel_id="CMA_AWARDS",
                search_query="CMA",
                open_via="search",
                label="CMA Awards",
                slot="live_event",
            )
        rid = _news_nav_for_instance(instance_id)
        return _target_from_named(
            kind="nav_fill",
            why="hierarchy_main_news_nav",
            channel_id=rid,
            shortcut_id=rid,
            nav_route=rid,
            open_via="nav",
            label=rid,
            slot="main_news",
        )

    from .stream_status import pick_filler_network

    if (live and live_kind != "entertainment") or top_slot in {"aux_sports", "live_event"}:
        # Sports window: sticky unused net (FOX/CBS/…), never dual ABC.
        net = pick_filler_network(instance_id, root=root)
        if net == "ABC":
            for cand in _LIVE_NET_ORDER:
                if cand == "ABC":
                    continue
                alt = pick_filler_network(instance_id, root=root, preferred=cand)
                if alt != "ABC":
                    net = alt
                    break
        return {
            "ok": True,
            "kind": "live_local",
            "network": net,
            "slot": top_slot,
            "live_preempt": True,
            "label": f"live:{net}",
            "why": "hierarchy_live_preempt",
            "hierarchy": {
                "daypart": hier.get("daypart"),
                "fill_order": fill[:5],
                "live_preempt": True,
                "live_kind": live_kind or "sports",
            },
        }

    # Non-live main_linear (and similar): distinct DMA local.
    net = pick_filler_network(instance_id, root=root, preferred=None)
    return {
        "ok": True,
        "kind": "fill_local",
        "network": net,
        "slot": top_slot,
        "live_preempt": False,
        "label": f"{top_slot}:{net}",
        "why": "hierarchy_fill_order",
        "hierarchy": {
            "daypart": hier.get("daypart"),
            "fill_order": fill[:5],
            "live_preempt": False,
        },
    }


def open_recovery_target(
    instance_id: str,
    *,
    job: dict[str, Any] | None = None,
    root: Path | None = None,
    failover: bool = False,
) -> dict[str, Any]:
    """Resolve + open the schedule/hierarchy target on this instance."""
    root = ensure_data_layout(root)
    target = resolve_recovery_target(instance_id, job=job, root=root)
    steps: list[dict[str, Any]] = [{"step": "resolve_target", **{k: target.get(k) for k in ("kind", "why", "label", "network", "channel_id", "shortcut_id", "slot")}}]

    kind = str(target.get("kind") or "")
    if kind in {"scheduled_job", "plan_assignment", "nav_fill"}:
        from .heartbeat_fix import _reopen_channel

        job_blob = dict(target.get("job") or job or {})
        if target.get("nav_route") and not job_blob.get("nav_route"):
            job_blob["nav_route"] = target["nav_route"]
        if target.get("open_via") and not job_blob.get("open_via"):
            job_blob["open_via"] = target["open_via"]
        if target.get("search_query") and not (job_blob.get("guide") or {}).get("search_query"):
            job_blob["guide"] = {
                **dict(job_blob.get("guide") or {}),
                "search_query": target["search_query"],
            }
        opened = _reopen_channel(
            instance_id,
            job=job_blob,
            channel_id=str(target.get("channel_id") or "") or None,
            shortcut_id=str(target.get("shortcut_id") or "") or None,
            root=root,
        )
        # Search query stamped on guide when shortcut missing.
        if not opened.get("ok") and target.get("search_query"):
            try:
                from .streamers_open import search_open

                q = str(target["search_query"])
                so = search_open(query=q, instance_id=instance_id, root=root)
                opened = {
                    "ok": bool(so.get("ok")),
                    "via": "schedule_search",
                    "query": q,
                    "result": so,
                }
            except Exception as exc:  # noqa: BLE001
                opened = {"ok": False, "via": "schedule_search", "error": str(exc)}
        steps.append(
            {
                "step": "open_scheduled",
                **{
                    k: opened.get(k)
                    for k in ("ok", "via", "error", "shortcut_id", "channel_id", "query", "nav_route")
                },
            }
        )
        if opened.get("ok") and not opened.get("skipped"):
            return {
                "ok": True,
                "via": "schedule",
                "target": target,
                "steps": steps,
                "network": None,
                "selected_title": None,
                "channel_title": None,
            }
        # Named capture (MNF_ESPN / FOX_NEWS / CMA …) must NEVER fall through to Atlanta
        # FOX/NBC — that is how locked boxes lost the intended feed.
        return {
            "ok": False,
            "via": "schedule_failed_no_local_fallback",
            "error": opened.get("error") or "scheduled_open_failed",
            "target": target,
            "steps": steps,
            "opened": opened,
        }

    net = str(target.get("network") or "")
    if not net:
        from .stream_status import pick_filler_network

        net = pick_filler_network(instance_id, root=root)

    # Live window: open from the *guide* now-cell (GA/AL NFL/CFB). Never fall
    # through to Atlanta flagship — that is how dual recovery kept landing on Opry.
    live_window = kind == "live_local" or bool(target.get("live_preempt"))
    if live_window:
        avoid: set[str] = set()
        try:
            from .stream_status import fleet_rows

            for row in fleet_rows(root):
                if str(row.get("instance_id") or "") == instance_id:
                    continue
                if row.get("program_key"):
                    avoid.add(str(row["program_key"]))
        except Exception:
            pass
        nets: list[str] = []
        if net:
            nets.append(net)
        for n in _LIVE_NET_ORDER:
            if n not in nets:
                nets.append(n)
        from .us_locals import open_live_sports_local

        for try_net in nets:
            try:
                live = open_live_sports_local(
                    try_net,
                    instance_id=instance_id,
                    open_player=True,
                    avoid_program_keys=avoid,
                    root=root,
                )
            except Exception as exc:  # noqa: BLE001
                steps.append(
                    {
                        "step": "open_live_sports",
                        "ok": False,
                        "network": try_net,
                        "error": str(exc),
                    }
                )
                continue
            steps.append(
                {
                    "step": "open_live_sports",
                    "ok": bool(live.get("ok")),
                    "network": try_net,
                    "via": live.get("via"),
                    "error": live.get("error"),
                    "title": live.get("selected_title") or live.get("channel_title"),
                    "program": live.get("program_title"),
                }
            )
            if live.get("ok"):
                return {
                    "ok": True,
                    "via": "live_sports_section",
                    "target": target,
                    "steps": steps,
                    "network": live.get("network") or try_net,
                    "pick": live.get("pick"),
                    "selected_title": live.get("selected_title"),
                    "channel_title": live.get("channel_title"),
                    "program_key": live.get("program_key"),
                    "program_title": live.get("program_title"),
                    "error": None,
                }
        return {
            "ok": False,
            "via": "live_sports_section",
            "target": target,
            "steps": steps,
            "network": net,
            "error": "no_ga_al_live_sports_in_guide",
            "selected_title": None,
            "channel_title": None,
            "program_key": None,
        }

    from .heartbeat_fix import open_booth_local

    local = open_booth_local(
        instance_id,
        network=net,
        failover=failover,
        root=root,
    )
    steps.append(
        {
            "step": "open_hierarchy_local",
            "ok": bool(local.get("ok")),
            "network": net,
            "via": local.get("via"),
            "error": local.get("error"),
            "title": local.get("channel_title")
            or local.get("selected_title")
            or local.get("title"),
        }
    )
    return {
        "ok": bool(local.get("ok")),
        "via": "hierarchy_local",
        "target": target,
        "steps": steps,
        "network": net,
        "pick": local.get("pick"),
        "selected_title": local.get("selected_title") or local.get("channel_title"),
        "channel_title": local.get("channel_title") or local.get("selected_title"),
        "error": local.get("error"),
        "program_key": local.get("program_key"),
    }
