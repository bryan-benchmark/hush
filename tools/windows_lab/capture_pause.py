"""Owner pause / booth hold — farm_loop + desk honor this flag.

Modes:
  Owner hold (watching / teaching):
    python -m tools.windows_lab.capture_pause on --owner-hold --why "FOX NEWS"
    → booth + 6h cap; desk/farm hands off TV (no retune)

  Agent booth (short ADB work):
    python -m tools.windows_lab.capture_pause on --booth --why "catalog scan"
    → no record + desk skips Streamers ADB; default 90m, hard cap 6h

  Pause (record only):
    python -m tools.windows_lab.capture_pause on --why "label compute"
    → no new TV record; overnight/record-off also hands off retune

  Farm record: booth clear + do_record=true → desk/farm may dump/recover/open

Resume:
  python -m tools.windows_lab.capture_pause off

Never Disable-ScheduledTask for labeling or agent ADB — use this flag.
``OHushDeskOrchestrator`` / ``OHushCaptureFarmRunDue`` / ``OHushFarmLoop`` must
stay Enabled; farm_loop re-enables them if left Disabled.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .coverage_farm import indexes_dir

FLAG_NAME = "capture_pause.json"
DEFAULT_BOOTH_TTL_MIN = 90
HARD_CAP_BOOTH_TTL_MIN = 6 * 60  # even --no-expire cannot exceed this


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def flag_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / FLAG_NAME


def handoff_board_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / "HANDOFF.md"


def _default_booth_ttl_min() -> int:
    try:
        return max(5, int(os.environ.get("OHUSH_BOOTH_TTL_MIN") or DEFAULT_BOOTH_TTL_MIN))
    except ValueError:
        return DEFAULT_BOOTH_TTL_MIN


def _write_handoff(payload: dict[str, Any], root: Path | None = None) -> Path:
    board = handoff_board_path(root)
    if not payload.get("active"):
        board.write_text(
            "\n".join(
                [
                    "# Booth handoff",
                    "",
                    f"Cleared `{payload.get('cleared_utc') or _now()}` — desk may ADB again.",
                    "",
                    "Agent: take booth with `capture_pause on --booth --why \"…\"` before any ADB.",
                    "Desk: skips Streamers ADB while `booth: true`.",
                    "Booth expires (default 90m / OHUSH_BOOTH_TTL_MIN); hard cap 6h.",
                    "Never Disable-ScheduledTask — booth/pause only; farm_loop re-enables core tasks.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return board
    until = payload.get("until_utc")
    lines = [
        "# Booth handoff — LOCKED",
        "",
        f"Owner: **{payload.get('owner') or 'agent'}**",
        f"Since: `{payload.get('set_utc')}`",
        f"Until: `{until or 'unknown'}`",
        f"Why: {payload.get('why')}",
        "",
        "Desk must **not** dump / recover / rematchimize / guide-catalog / hush-open on Streamers.",
        "Record stays off until booth clears (or expires).",
        "Release: `python -m tools.windows_lab.capture_pause off`",
        "",
        "```json",
        json.dumps(payload, indent=2),
        "```",
        "",
    ]
    board.write_text("\n".join(lines), encoding="utf-8")
    return board


def reclaim_expired_pause(root: Path | None = None) -> dict[str, Any] | None:
    """Clear pause/booth when ``until_utc`` has passed. Returns clear receipt or None."""
    path = flag_path(root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if not data.get("active"):
        return None
    until = _parse_utc(data.get("until_utc"))
    set_at = _parse_utc(data.get("set_utc"))
    now = _now_dt()
    # Legacy booths with no until: expire after default TTL from set_utc.
    if until is None and set_at is not None and data.get("booth"):
        until = set_at + timedelta(minutes=_default_booth_ttl_min())
    if until is None:
        return None
    if now < until:
        return None
    out = set_paused(False, root=root)
    out["expired"] = True
    out["until_utc"] = until.isoformat()
    out["why_expired"] = data.get("why")
    try:
        from .farm_ops import emit

        emit(
            "booth_expired",
            detail=f"auto-cleared booth/pause past {until.isoformat()}",
            ok=True,
            extra={"until_utc": until.isoformat(), "why": data.get("why")},
            root=root,
        )
    except Exception:
        pass
    return out


def is_paused(root: Path | None = None) -> dict[str, Any]:
    reclaim_expired_pause(root)
    path = flag_path(root)
    if not path.is_file():
        return {"active": False, "booth": False, "path": str(path)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"active": False, "booth": False, "path": str(path), "error": "bad_json"}
    return {
        "active": bool(data.get("active")),
        "booth": bool(data.get("booth")),
        "owner": data.get("owner") or "",
        "why": data.get("why"),
        "set_utc": data.get("set_utc"),
        "until_utc": data.get("until_utc"),
        "path": str(path),
        **{
            k: v
            for k, v in data.items()
            if k not in {"active", "booth", "owner", "why", "set_utc", "until_utc"}
        },
    }


def booth_held(root: Path | None = None) -> bool:
    """True when agent/owner holds exclusive Streamers ADB (desk must no-op dumps)."""
    p = is_paused(root)
    return bool(p.get("active") and p.get("booth"))


def set_paused(
    active: bool,
    *,
    why: str = "",
    booth: bool = False,
    owner: str = "",
    ttl_minutes: int | None = None,
    until_utc: str | None = None,
    no_expire: bool = False,
    password: str | None = None,
    skip_policy_gate: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    root = ensure_data_layout(root)
    path = flag_path(root)
    if not active:
        if path.is_file():
            path.unlink()
        out = {"active": False, "booth": False, "cleared_utc": _now(), "path": str(path)}
        out["handoff"] = str(_write_handoff(out, root))
        # Leaving desk Disabled after booth was the olympics footgun — heal on off.
        try:
            from .ohush_tasks import ensure_ohush_tasks_enabled

            out["ohush_tasks"] = ensure_ohush_tasks_enabled(root=root)
        except Exception as exc:  # noqa: BLE001
            out["ohush_tasks"] = {"ok": False, "error": str(exc)}
        try:
            from .record_policy import clear_exception

            out["record_policy"] = clear_exception(root=root, why="capture_pause_off")
        except Exception as exc:  # noqa: BLE001
            out["record_policy"] = {"ok": False, "error": str(exc)}
        return out

    if not skip_policy_gate:
        try:
            from .record_policy import evaluate_record_policy, require_password_for_record_off

            pol = evaluate_record_policy(root=root)
            if pol.get("must_record"):
                gate = require_password_for_record_off(
                    password,
                    why=why or ("booth" if booth else "capture_pause"),
                    set_by=owner or ("agent" if booth else "owner"),
                    root=root,
                )
                if not gate.get("ok"):
                    return {
                        "ok": False,
                        "active": False,
                        "error": "record_policy_password_required",
                        "gate": gate,
                        "policy": pol,
                    }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "active": False,
                "error": f"record_policy_gate:{exc}",
            }

    set_at = _now_dt()
    until_dt: datetime | None = None
    if until_utc:
        until_dt = _parse_utc(until_utc)
        if until_dt is None:
            raise ValueError(f"bad until_utc: {until_utc}")
    elif ttl_minutes is not None:
        until_dt = set_at + timedelta(minutes=max(1, int(ttl_minutes)))
    elif booth:
        # Agent ADB booth: default 90m. Owner hold / --no-expire: hard cap only (6h).
        owner_hold = no_expire or (owner or "").strip().lower() == "owner"
        mins = HARD_CAP_BOOTH_TTL_MIN if owner_hold else _default_booth_ttl_min()
        until_dt = set_at + timedelta(minutes=mins)
    else:
        # Record-only pause: optional TTL; no default (owner may want open-ended).
        if not no_expire and ttl_minutes is None:
            until_dt = None

    # Hard cap for booth so a forgotten lock cannot eat a whole sports night.
    if booth and until_dt is not None:
        hard = set_at + timedelta(minutes=HARD_CAP_BOOTH_TTL_MIN)
        if until_dt > hard:
            until_dt = hard

    payload: dict[str, Any] = {
        "active": True,
        "booth": bool(booth),
        "owner": owner or ("agent" if booth else "owner"),
        "why": why
        or (
            "booth hold — agent owns Streamers ADB; desk no-ops dumps"
            if booth
            else "owner pause — no TV record until capture_pause off"
        ),
        "set_utc": set_at.isoformat(),
        "resume": "python -m tools.windows_lab.capture_pause off",
        "then": (
            "desk resumes ADB after off; re-enable Nougat32 + Nougat32_1 for 2-stream capture"
            if booth
            else "re-enable Nougat32 + Nougat32_1 and launch when ready for 2-stream capture"
        ),
    }
    if until_dt is not None:
        payload["until_utc"] = until_dt.isoformat()
        payload["ttl_minutes"] = int(round((until_dt - set_at).total_seconds() / 60.0))
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    payload["path"] = str(path)
    payload["handoff"] = str(_write_handoff(payload, root))
    return payload


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Pause / resume TV capture; optional booth ADB hold")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    on = sub.add_parser("on", help="Pause new TV recording (add --booth for exclusive ADB)")
    on.add_argument("--why", default="granularity / label compute focus")
    on.add_argument(
        "--booth",
        action="store_true",
        help="Exclusive booth hold: desk skips all Streamers ADB until off/expiry",
    )
    on.add_argument("--owner", default="", help="Who holds the booth (default agent if --booth)")
    on.add_argument(
        "--ttl-minutes",
        type=int,
        default=None,
        help=f"Auto-clear after N minutes (agent booth default {DEFAULT_BOOTH_TTL_MIN})",
    )
    on.add_argument("--until", dest="until_utc", default="", help="Auto-clear at UTC ISO timestamp")
    on.add_argument(
        "--no-expire",
        action="store_true",
        help="Booth: use hard-cap TTL only (6h), not the 90m default",
    )
    on.add_argument(
        "--owner-hold",
        action="store_true",
        help="Owner is watching/teaching: booth + 6h cap (no 90m surprise expiry)",
    )
    on.add_argument("--stop-instances", action="store_true", help="Disable+stop running BlueStacks")
    on.add_argument(
        "--password",
        default="",
        help="Required outside 02–06 ET (always-record policy) to pause/booth",
    )
    sub.add_parser("off", help="Clear pause/booth flag (does not auto-launch BlueStacks)")
    sub.add_parser("reclaim", help="Clear pause/booth if until_utc has passed")
    args = p.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(is_paused(), indent=2))
        return 0
    if args.cmd == "reclaim":
        out = reclaim_expired_pause()
        print(json.dumps(out or {"ok": True, "expired": False, **is_paused()}, indent=2, default=str))
        return 0
    if args.cmd == "on":
        owner_hold = bool(getattr(args, "owner_hold", False))
        out = set_paused(
            True,
            why=args.why,
            booth=bool(args.booth) or owner_hold,
            owner=str(args.owner or ("owner" if owner_hold else "")),
            ttl_minutes=args.ttl_minutes,
            until_utc=str(args.until_utc or "") or None,
            no_expire=bool(args.no_expire) or owner_hold,
            password=str(getattr(args, "password", "") or ""),
        )
        if out.get("ok") is False:
            print(json.dumps(out, indent=2, default=str))
            return 2
        if args.stop_instances:
            from .instances import list_running_engines, stop_bluestacks, upsert_instance

            stopped = []
            for eng in list_running_engines():
                upsert_instance(eng, {"enabled": False})
                stopped.append(stop_bluestacks(eng, hard=True))
            out["stopped"] = stopped
        print(json.dumps(out, indent=2, default=str))
        return 0
    if args.cmd == "off":
        print(json.dumps(set_paused(False), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
