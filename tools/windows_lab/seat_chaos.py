"""Chaos probes for seat_agent beachball recovery.

Mess the Streamers UI between reconciles, then assert the seat agent
brings WANT back to fullscreen + tape. Every round times recovery and
writes a lesson. Failures are root-caused — not soft skips.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import ensure_data_layout, farm_dir


# Soft budgets (seconds) — beating these is the continuous lesson target.
# Exceeding budget while still recovering is a lesson, not a hard fail.
# Hard fail = never got back on WANT+tape+player.
RECOVER_BUDGET_S: dict[str, float] = {
    "back_spam": 45.0,
    "open_guide": 60.0,
    "wrong_section": 90.0,
    "home": 120.0,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _inst(instance_id: str, *, root: Path) -> dict[str, Any]:
    from .instances import get_instance

    return get_instance(instance_id, root=root)


def _chaos_dir(root: Path) -> Path:
    d = farm_dir(root) / "chaos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _scoreboard_path(root: Path) -> Path:
    return _chaos_dir(root) / "recover_scoreboard.json"


def _lessons_path(root: Path) -> Path:
    return _chaos_dir(root) / "recover_lessons.jsonl"


def load_scoreboard(*, root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    p = _scoreboard_path(root)
    if not p.is_file():
        return {"updated_utc": None, "by_disrupt": {}}
    try:
        row = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"updated_utc": None, "by_disrupt": {}}
    return row if isinstance(row, dict) else {"updated_utc": None, "by_disrupt": {}}


def _percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    xs = sorted(vals)
    if len(xs) == 1:
        return float(xs[0])
    idx = min(len(xs) - 1, max(0, int(round((len(xs) - 1) * p))))
    return float(xs[idx])


def record_recover_timing(
    *,
    disrupt: str,
    instance_id: str,
    recover_s: float,
    ok: bool,
    budget_s: float,
    root: Path,
    root_cause: dict[str, Any] | None = None,
    lesson: str | None = None,
) -> dict[str, Any]:
    """Update rolling scoreboard + append lesson. Continuous time-shrink target."""
    board = load_scoreboard(root=root)
    by = dict(board.get("by_disrupt") or {})
    row = dict(by.get(disrupt) or {})
    history = [
        float(x)
        for x in (row.get("ok_history_s") or [])
        if isinstance(x, (int, float))
    ]
    fails = int(row.get("fail_n") or 0)
    best = row.get("best_ok_s")
    if ok:
        history = (history + [float(recover_s)])[-40:]
        best_f = float(best) if isinstance(best, (int, float)) else None
        if best_f is None or float(recover_s) < best_f:
            best = float(recover_s)
            improved = True
        else:
            improved = False
    else:
        fails += 1
        improved = False

    med = _percentile(history, 0.5)
    p90 = _percentile(history, 0.9)
    last_ok = float(recover_s) if ok else row.get("last_ok_s")
    under_budget = bool(ok and recover_s <= budget_s)
    entry = {
        "disrupt": disrupt,
        "instance_id": instance_id,
        "ok_n": len(history),
        "fail_n": fails,
        "best_ok_s": best,
        "last_ok_s": last_ok,
        "median_ok_s": med,
        "p90_ok_s": p90,
        "budget_s": budget_s,
        "last_recover_s": float(recover_s),
        "last_ok": bool(ok),
        "last_under_budget": under_budget,
        "improved_best": bool(improved),
        "ok_history_s": history,
        "updated_utc": _now(),
    }
    by[disrupt] = entry
    board = {"updated_utc": _now(), "by_disrupt": by}
    _scoreboard_path(root).write_text(json.dumps(board, indent=2), encoding="utf-8")

    lesson_row = {
        "utc": _now(),
        "disrupt": disrupt,
        "instance_id": instance_id,
        "ok": bool(ok),
        "recover_s": round(float(recover_s), 3),
        "budget_s": budget_s,
        "under_budget": under_budget,
        "improved_best": bool(improved),
        "best_ok_s": best,
        "median_ok_s": med,
        "lesson": lesson
        or (
            f"FAIL root-cause required — {disrupt} did not restore WANT"
            if not ok
            else (
                f"beat best {best:.1f}s"
                if improved
                else (
                    f"under budget {budget_s:.0f}s"
                    if under_budget
                    else f"SLOW {recover_s:.1f}s > budget {budget_s:.0f}s — shrink path"
                )
            )
        ),
        "root_cause": root_cause,
    }
    with _lessons_path(root).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(lesson_row, ensure_ascii=False) + "\n")
    return {"scoreboard": entry, "lesson": lesson_row}


def diagnose_recover_failure(
    *,
    disrupt: str,
    mess: dict[str, Any],
    mid: dict[str, Any],
    rec: dict[str, Any],
    after: dict[str, Any],
    lease_wait: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bigger issue: name the gate that blocked beachball recovery."""
    reasons: list[str] = []
    steps = list(rec.get("steps") or [])
    action = str(rec.get("action") or "")
    reason = str(rec.get("reason") or "")

    if reason.startswith("lease_held") or action == "skipped" and "lease" in reason:
        reasons.append("lease_held_blocked_reconcile")
    if reason == "adb_dead" or any(
        s.get("step") == "adb" and not s.get("ok") for s in steps
    ):
        reasons.append("adb_dead")
    if reason == "tape_start_failed" or any(
        s.get("step") == "tape_start" and not s.get("ok") for s in steps
    ):
        reasons.append("tape_start_failed")
    if "open_failed" in reason or any(
        s.get("step") == "retune" and s.get("opened") is False for s in steps
    ):
        reasons.append("open_failed_keep_prior_tape")
    if "storm_hold" in reason or "schedule_open_cooldown" in reason:
        reasons.append(f"recover_gated:{reason}")
    if "beachball_exhausted" in reason:
        reasons.append("beachball_exhausted")
    if not after.get("tape_ok"):
        reasons.append("tape_still_dark")
    if not after.get("on_want"):
        reasons.append("stamp_or_channel_mismatch")
    place = str(after.get("place") or mid.get("place") or "")
    if place in {"section_grid", "guide", "guide_rail", "guide_like", "bluestacks_home"}:
        reasons.append(f"stuck_ui:{place}")
    if place == "bluestacks_home":
        reasons.append("streamers_not_foreground")
    if lease_wait and not (lease_wait.get("after_mess") or {}).get("ok"):
        reasons.append("lease_wait_timeout_after_mess")

    # Slowest / last failing step for the desk.
    fail_steps = [
        s
        for s in steps
        if isinstance(s, dict)
        and s.get("ok") is False
        and s.get("step") not in {None, "lease_clear"}
    ]
    primary = reasons[0] if reasons else (reason or action or "unknown_recover_fail")
    return {
        "primary": primary,
        "reasons": reasons,
        "disrupt": disrupt,
        "mess_place": mess.get("place"),
        "mid_place": mid.get("place"),
        "after_place": after.get("place"),
        "reconcile_action": action,
        "reconcile_reason": reason or None,
        "fail_steps": [
            {k: s.get(k) for k in ("step", "ok", "error", "reason", "opened", "why") if s.get(k) is not None}
            for s in fail_steps[-6:]
        ],
        "severity": (
            f"{disrupt} chaos recover failed: {primary}. "
            "This is a desk defect — fix the named gate, do not soften the test."
        ),
    }


def _lesson_from_round(
    *,
    ok: bool,
    disrupt: str,
    recover_s: float,
    budget_s: float,
    rec: dict[str, Any],
    root_cause: dict[str, Any] | None,
    scoreboard_before: dict[str, Any] | None,
) -> str:
    if not ok and root_cause:
        return str(root_cause.get("severity") or "recover failed")
    steps = list(rec.get("steps") or [])
    heavy = [
        s.get("step")
        for s in steps
        if isinstance(s, dict) and s.get("step") in {"retune", "tape_start", "ensure_fullscreen", "adb"}
    ]
    path = "→".join(str(x) for x in heavy) or str(rec.get("action") or "?")
    prev_best = None
    if scoreboard_before:
        b = (scoreboard_before.get("by_disrupt") or {}).get(disrupt) or {}
        if isinstance(b.get("best_ok_s"), (int, float)):
            prev_best = float(b["best_ok_s"])
    if prev_best is not None and recover_s < prev_best:
        return f"NEW BEST {recover_s:.1f}s (was {prev_best:.1f}s) via {path}"
    if recover_s <= budget_s:
        return f"ok {recover_s:.1f}s ≤ budget {budget_s:.0f}s via {path}"
    return (
        f"SLOW {recover_s:.1f}s > budget {budget_s:.0f}s via {path} — "
        "prefer ensure_fullscreen before full retune when stamp already matches"
    )


def disrupt_open_guide(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """Push seat into guide / All channels rail."""
    root = ensure_data_layout(root)
    from .instances import adb
    from .streamers_nav import atom_ensure_guide, observe

    inst = _inst(instance_id, root=root)
    obs = observe(inst, root=root, traj_id="chaos", step=0, tag="pre_guide")
    out = atom_ensure_guide(
        inst, obs, root, "chaos", 1, need_us_sports=False, need_section=None
    )
    after = observe(inst, root=root, traj_id="chaos", step=1, tag="post_guide")
    # Extra Back once often leaves tiny-preview → rail.
    if after.get("place") in {"player", "player_or_blank", "player_chrome", "player_fullscreen"}:
        adb(inst, ["shell", "input", "keyevent", "4"])
        time.sleep(0.8)
        after = observe(inst, root=root, traj_id="chaos", step=2, tag="post_back")
    return {
        "op": "open_guide",
        "ok": True,
        "place": after.get("place"),
        "ensure": {k: out.get(k) for k in ("ok", "error") if out.get(k) is not None},
    }


def disrupt_back_spam(instance_id: str, *, root: Path | None = None, n: int = 3) -> dict[str, Any]:
    """Spam Back — leaves player for guide / home chrome."""
    root = ensure_data_layout(root)
    from .instances import adb
    from .streamers_nav import observe

    inst = _inst(instance_id, root=root)
    for _ in range(max(1, n)):
        adb(inst, ["shell", "input", "keyevent", "4"])
        time.sleep(0.45)
    after = observe(inst, root=root, traj_id="chaos", step=0, tag="post_back_spam")
    return {"op": "back_spam", "ok": True, "n": n, "place": after.get("place")}


def disrupt_open_wrong_section(
    instance_id: str,
    *,
    section: str = "US SPORTS",
    root: Path | None = None,
) -> dict[str, Any]:
    """Open a wrong US * SECTION so seat is off WANT parent."""
    root = ensure_data_layout(root)
    from .streamers_nav import atom_ensure_guide, atom_open_section, observe

    inst = _inst(instance_id, root=root)
    obs = observe(inst, root=root, traj_id="chaos", step=0, tag="pre_wrong")
    atom_ensure_guide(
        inst, obs, root, "chaos", 1, need_us_sports=False, need_section=None
    )
    obs2 = observe(inst, root=root, traj_id="chaos", step=1, tag="pre_section")
    out = atom_open_section(
        inst, obs2, section=section, root=root, traj_id="chaos", step=2
    )
    after = observe(inst, root=root, traj_id="chaos", step=3, tag="post_wrong")
    return {
        "op": "wrong_section",
        "section": section,
        "ok": bool(out.get("ok")),
        "place": after.get("place"),
    }


def disrupt_home_blur(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """HOME key — leaves Streamers for launcher (worst case)."""
    root = ensure_data_layout(root)
    from .instances import adb
    from .streamers_nav import observe

    inst = _inst(instance_id, root=root)
    adb(inst, ["shell", "input", "keyevent", "3"])
    time.sleep(1.0)
    after = observe(inst, root=root, traj_id="chaos", step=0, tag="post_home")
    return {"op": "home", "ok": True, "place": after.get("place")}


DISRUPTORS: dict[str, Callable[..., dict[str, Any]]] = {
    "open_guide": disrupt_open_guide,
    "back_spam": disrupt_back_spam,
    "wrong_section": disrupt_open_wrong_section,
    "home": disrupt_home_blur,
}


def _seat_ok(row: dict[str, Any]) -> bool:
    return bool(row.get("ok")) and str(row.get("action") or "") in {
        "hold",
        "retuned",
        "recovered",
        "tape_started",
        "freeze_restarted",
    }


def _wait_lease_clear(instance_id: str, *, root: Path, timeout_s: float = 120.0) -> dict[str, Any]:
    """Do not fight an in-flight desk/watchdog retune — wait, then beachball."""
    from .pipeline_lease import lease_held

    deadline = time.time() + max(0.0, timeout_s)
    last: dict[str, Any] = {}
    t0 = time.time()
    while time.time() < deadline:
        last = lease_held(instance_id, root=root) or {}
        if not last.get("held"):
            return {
                "ok": True,
                "waited": True,
                "wait_s": round(time.time() - t0, 3),
                "lease": last,
            }
        time.sleep(1.0)
    return {
        "ok": False,
        "waited": True,
        "wait_s": round(time.time() - t0, 3),
        "lease": last,
        "error": "lease_wait_timeout",
    }


def run_chaos_round(
    instance_id: str,
    *,
    disrupt: str,
    root: Path | None = None,
    minutes: float = 20.0,
    settle_s: float = 1.5,
    budget_s: float | None = None,
) -> dict[str, Any]:
    """One disrupt → one reconcile. Times recovery; failures get root-cause."""
    root = ensure_data_layout(root)
    from .seat_agent import board_want, reconcile_seat, _live_session, _probe_ui, _on_want

    want_info = board_want(instance_id, root=root)
    want = str(want_info.get("want") or "")
    fn = DISRUPTORS.get(disrupt)
    if not fn:
        return {"ok": False, "error": f"unknown_disrupt:{disrupt}", "want": want or None}

    budget = float(
        budget_s
        if budget_s is not None
        else RECOVER_BUDGET_S.get(disrupt, float(os.environ.get("OHUSH_CHAOS_BUDGET_S") or 90.0))
    )
    board_before = load_scoreboard(root=root)

    lease_wait = _wait_lease_clear(instance_id, root=root, timeout_s=90.0)
    mess = fn(instance_id, root=root)
    time.sleep(settle_s)
    mid_probe = _probe_ui(instance_id, root=root)
    mid_live = _live_session(instance_id, root=root)
    mid = {
        "place": mid_probe.get("place"),
        "tape_ok": mid_live.get("tape_ok"),
        "player": mid_probe.get("player"),
    }
    # After mess, wait again — watchdog may have grabbed the box mid-chaos.
    lease_wait2 = _wait_lease_clear(instance_id, root=root, timeout_s=90.0)

    t0 = time.perf_counter()
    rec = reconcile_seat(
        instance_id,
        root=root,
        minutes=minutes,
        want_record=True,
        max_recover_attempts=3,
    )
    recover_s = time.perf_counter() - t0

    live = _live_session(instance_id, root=root)
    probe = _probe_ui(instance_id, root=root)
    on = (
        bool(want)
        and bool(live.get("tape_ok"))
        and _on_want(instance_id, want, live.get("session_id"), root=root)
    )
    player = bool(probe.get("player") or probe.get("place") in {"dump_dead", "unknown"})
    after = {
        "want": want or None,
        "on_want": on,
        "tape_ok": live.get("tape_ok"),
        "place": probe.get("place"),
        "player": probe.get("player"),
        "session_id": live.get("session_id"),
    }
    ok = _seat_ok(rec) and on and bool(live.get("tape_ok")) and player
    under_budget = bool(ok and recover_s <= budget)

    root_cause = None
    if not ok:
        root_cause = diagnose_recover_failure(
            disrupt=disrupt,
            mess=mess if isinstance(mess, dict) else {},
            mid=mid,
            rec={**rec, "steps": rec.get("steps") or []},
            after=after,
            lease_wait={
                "before": lease_wait,
                "after_mess": lease_wait2,
            },
        )

    lesson = _lesson_from_round(
        ok=ok,
        disrupt=disrupt,
        recover_s=recover_s,
        budget_s=budget,
        rec=rec,
        root_cause=root_cause,
        scoreboard_before=board_before,
    )
    timing = record_recover_timing(
        disrupt=disrupt,
        instance_id=instance_id,
        recover_s=recover_s,
        ok=ok,
        budget_s=budget,
        root=root,
        root_cause=root_cause,
        lesson=lesson,
    )

    return {
        "ok": ok,
        "disrupt": disrupt,
        "mess": mess,
        "recover_s": round(recover_s, 3),
        "budget_s": budget,
        "under_budget": under_budget,
        "slow": bool(ok and not under_budget),
        "lesson": lesson,
        "root_cause": root_cause,
        "timing": timing.get("scoreboard"),
        "lease_wait": {
            "before": {k: lease_wait.get(k) for k in ("ok", "error", "wait_s")},
            "after_mess": {k: lease_wait2.get(k) for k in ("ok", "error", "wait_s")},
        },
        "mid": mid,
        "reconcile": {
            "ok": rec.get("ok"),
            "action": rec.get("action"),
            "reason": rec.get("reason"),
            "place": rec.get("place"),
            "steps_n": len(rec.get("steps") or []),
        },
        "after": after,
        "utc": _now(),
    }


def run_beachball_suite(
    instance_id: str,
    *,
    root: Path | None = None,
    minutes: float = 20.0,
    disrupts: list[str] | None = None,
) -> dict[str, Any]:
    """Run disruptors in sequence; each must recover before the next mess.

    Times every recover. Failure aborts the suite with root_cause — that is the
    bigger issue to fix, not a soft skip.
    """
    root = ensure_data_layout(root)
    names = list(disrupts or ["open_guide", "back_spam", "wrong_section"])
    rounds: list[dict[str, Any]] = []
    for name in names:
        rounds.append(
            run_chaos_round(
                instance_id,
                disrupt=name,
                root=root,
                minutes=minutes,
            )
        )
        if not rounds[-1].get("ok"):
            break

    ok = all(r.get("ok") for r in rounds) if rounds else False
    recovers = [float(r["recover_s"]) for r in rounds if r.get("ok") and "recover_s" in r]
    failed = next((r for r in rounds if not r.get("ok")), None)
    out = {
        "ok": ok,
        "instance_id": instance_id,
        "rounds": rounds,
        "passed": sum(1 for r in rounds if r.get("ok")),
        "n": len(rounds),
        "recover_s_total": round(sum(recovers), 3) if recovers else None,
        "recover_s_max": round(max(recovers), 3) if recovers else None,
        "all_under_budget": bool(ok and all(r.get("under_budget") for r in rounds)),
        "lessons": [r.get("lesson") for r in rounds],
        "root_cause": (failed or {}).get("root_cause"),
        "scoreboard": load_scoreboard(root=root).get("by_disrupt"),
        "utc": _now(),
    }
    dest = _chaos_dir(root) / f"beachball_{instance_id}_{int(time.time())}.json"
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    out["path"] = str(dest)
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(
        description="Seat beachball chaos — time recover, lesson shrink, root-cause fails"
    )
    p.add_argument("instance_id", nargs="?", default="Nougat32")
    p.add_argument(
        "--disrupt",
        action="append",
        dest="disrupts",
        help="Disruptor name (repeatable). Default: open_guide,back_spam,wrong_section",
    )
    p.add_argument("--minutes", type=float, default=20.0)
    p.add_argument(
        "--scoreboard",
        action="store_true",
        help="Print recover scoreboard only",
    )
    args = p.parse_args(argv)
    if args.scoreboard:
        print(json.dumps(load_scoreboard(), indent=2))
        return 0
    out = run_beachball_suite(
        args.instance_id,
        minutes=args.minutes,
        disrupts=args.disrupts,
    )
    # Compact human line first — times + fail gate.
    summary = {
        "ok": out.get("ok"),
        "passed": out.get("passed"),
        "n": out.get("n"),
        "recover_s_max": out.get("recover_s_max"),
        "all_under_budget": out.get("all_under_budget"),
        "lessons": out.get("lessons"),
        "root_cause": (out.get("root_cause") or {}).get("primary")
        if out.get("root_cause")
        else None,
        "path": out.get("path"),
    }
    print(json.dumps(summary, indent=2))
    print(json.dumps(out, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
