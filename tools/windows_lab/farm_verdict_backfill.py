"""Drain prepared-session hops backlog via multichannel + consensus.

Intended for capture_pause days and overnight catch-up:

  python -m tools.windows_lab.farm_verdict_backfill --batch 2
  python -m tools.windows_lab.farm_verdict_backfill --batch 1 --until-hour-et 6

Each batch appends a verdict_ticks.jsonl audit row. Holds farm_label_lock
so FarmLoop cannot stack a second pass.

Overnight contract (must hold every night):
  • One worker owns the label lock for the whole window (until-hour-et).
  • Walk the prepared queue in order — never re-pick the same head session.
  • Do **not** stop when hops files exist (missing_hops==0); that left the
    help pile untouched while re-locking one Nov-14 take 23×.
  • Stop when the ET hour gate hits, the drain queue is exhausted, or
    several consecutive batches make no new locks and no help-pile drop.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .capture_pause import is_paused
from .farm_label_lock import acquire as acquire_label_lock
from .farm_label_lock import heartbeat as label_heartbeat
from .farm_label_lock import release as release_label_lock
from .farm_label_lock import status as label_lock_status
from .farm_multichannel_pass import drain_session_queue
from .farm_multichannel_pass import run as multichannel_run
from .farm_verdict_audit import append_verdict_tick, write_overnight_board
from .farm_worker import backlog_report

ET = ZoneInfo("America/New_York")

# After this many no-progress batches, overnight/backfill may exit early
# (queue empty of unlockable work). Window hour gate still wins first.
STAGNANT_BATCH_LIMIT = 3


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ollama_ok() -> dict[str, Any]:
    try:
        import urllib.request

        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as resp:
            ok = 200 <= int(resp.status) < 300
            return {"ok": ok, "status": int(resp.status)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _help_asks() -> int:
    try:
        return int(backlog_report().get("draft_help_asks") or 0)
    except Exception:
        return 0


def _prepare_unprepared(*, delete_video: bool = False) -> dict[str, Any]:
    """Write label_manifest for takes that only have audio — else drain skips them."""
    try:
        from .farm_archive import iter_takes, prepare_take
        from .farm_worker import _take_prepared

        prepared: list[dict[str, Any]] = []
        for take in iter_takes():
            if _take_prepared(take):
                continue
            prepared.append(
                prepare_take(take, delete_video=bool(delete_video), purge_stills=False)
            )
        return {
            "ok": True,
            "prepared_n": len(prepared),
            "sessions": [str(r.get("session") or "") for r in prepared if r.get("ok")],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "prepared_n": 0}


def _consensus_locked_n(multi: dict[str, Any]) -> int:
    raw = multi.get("consensus_locked_total")
    if raw is not None:
        return int(raw or 0)
    return sum(
        int(r.get("locked_n") or 0)
        for r in (multi.get("consensus") or multi.get("consensus_results") or [])
        if isinstance(r, dict)
    )


def run_batches(
    *,
    batch: int = 2,
    max_batches: int | None = None,
    hop_s: float = 5.0,
    require_pause: bool = False,
    until_hour_et: int | None = None,
    sleep_s: float = 2.0,
    trigger: str = "backfill",
    sessions: list[str] | None = None,
    skip_vision: bool = False,
    skip_acoustic: bool = False,
) -> dict[str, Any]:
    lock = acquire_label_lock(reason=f"verdict_backfill:{trigger}")
    if not lock.get("ok"):
        tick = {
            "utc": _now(),
            "ok": True,
            "trigger": trigger,
            "skip_reason": "label_pass_busy",
            "label_lock": label_lock_status(),
            "why": "another multichannel pass holds the single-flight lock",
        }
        append_verdict_tick(tick)
        return {"ok": True, "batches": 0, "skipped": tick, "lock": lock}

    ollama = _ollama_ok()
    if not ollama.get("ok"):
        append_verdict_tick(
            {
                "utc": _now(),
                "ok": False,
                "trigger": trigger,
                "skip_reason": "ollama_down",
                "error": ollama.get("error") or ollama,
                "why": "Ollama not reachable at :11434 — vision/ASR pass cannot run",
            }
        )
        release_label_lock()
        return {"ok": False, "batches": 0, "ollama": ollama}

    # Heartbeat immediately so desk/tape cannot treat a fresh holder as stale
    # within HEARTBEAT_STALE_SEC and spawn a second worker.
    label_heartbeat(phase="boot", note=f"verdict_backfill:{trigger}")
    prep = _prepare_unprepared(delete_video=False)
    if int(prep.get("prepared_n") or 0) > 0:
        label_heartbeat(
            phase="prepare",
            note=f"prepared_{prep.get('prepared_n')}",
            prepared_n=prep.get("prepared_n"),
        )

    results: list[dict[str, Any]] = []
    n = 0
    stagnant = 0
    processed: set[str] = set()
    # Build the drain queue once, then walk it. Re-querying all_prepared+limit=1
    # always returned the same head session (last night: fox_local ×23).
    if sessions is not None:
        queue = [str(s) for s in sessions if str(s).strip()]
        include_idle = True
    else:
        # Overnight/backfill: prefer unfinished + help-pile sessions first.
        # Idle ready (help=0) only after a full pass with work remaining.
        queue = drain_session_queue(include_idle_ready=False)
        include_idle = False
    cursor = 0
    stop_why: str | None = None

    try:
        while True:
            if require_pause and not is_paused().get("active"):
                stop_why = "pause_cleared"
                break
            if until_hour_et is not None and datetime.now(ET).hour >= int(until_hour_et):
                stop_why = f"until_hour_et:{until_hour_et}"
                break
            if max_batches is not None and n >= max_batches:
                stop_why = "max_batches"
                break

            if cursor >= len(queue):
                # One rebuild: pick up anything newly prepared / still needing help.
                if sessions is None:
                    more = drain_session_queue(
                        exclude=processed,
                        include_idle_ready=include_idle,
                    )
                    if not more and not include_idle:
                        # Second pass: allow idle ready once (consensus idempotent).
                        include_idle = True
                        more = drain_session_queue(
                            exclude=processed,
                            include_idle_ready=True,
                        )
                    if more:
                        queue.extend(more)
                    else:
                        stop_why = "queue_exhausted"
                        break
                else:
                    stop_why = "scoped_exhausted"
                    break
                if cursor >= len(queue):
                    stop_why = "queue_exhausted"
                    break

            chunk = queue[cursor : cursor + int(batch)]
            cursor += len(chunk)
            if not chunk:
                stop_why = "queue_exhausted"
                break

            label_heartbeat(
                phase="batch",
                session=chunk[0] if chunk else None,
                hop_i=n + 1,
                note=f"batch_{n + 1}:{','.join(chunk[:4])}",
            )
            help_before = _help_asks()
            try:
                multi = multichannel_run(
                    sessions=chunk,
                    limit=len(chunk),
                    hop_s=float(hop_s),
                    apply_consensus=True,
                    skip_vision=bool(skip_vision),
                    skip_acoustic=bool(skip_acoustic),
                )
                err = None
                ok = True
                mode = "scoped_sessions" if sessions is not None else "drain_queue"
            except Exception as exc:  # noqa: BLE001
                multi = {}
                err = str(exc)
                ok = False
                mode = "scoped_sessions" if sessions is not None else "drain_queue"

            help_after = _help_asks()
            locked_n = _consensus_locked_n(multi) if ok else 0
            help_delta = help_before - help_after
            for s in chunk:
                processed.add(s)

            tick = {
                "utc": _now(),
                "mode": mode,
                "ok": ok,
                "trigger": trigger,
                "sessions": list(multi.get("sessions") or chunk),
                "sessions_n": len(multi.get("sessions") or chunk),
                "consensus_locked": multi.get("consensus_locked_total", locked_n),
                "disagree_hops": multi.get("disagree_hops_total"),
                "triage_episodes": multi.get("triage_episodes"),
                "help_asks_before": help_before,
                "help_asks_after": help_after,
                "help_delta": help_delta,
                "processed_n": len(processed),
                "queue_remaining": max(0, len(queue) - cursor),
                "receipt": multi.get("receipt"),
                "error": err,
                "why": "verdict_backfill_batch",
            }
            append_verdict_tick(tick)
            results.append(tick)
            n += 1
            print(
                json.dumps(
                    {"batch": n, **{k: tick[k] for k in tick if k != "sessions"}},
                    default=str,
                ),
                flush=True,
            )
            if not ok:
                stop_why = "batch_error"
                break

            # Progress = new consensus locks or help pile dropped.
            if locked_n <= 0 and help_delta <= 0:
                stagnant += 1
            else:
                stagnant = 0
            # Only early-exit on stagnation when the hour gate is open-ended
            # (manual backfill). Overnight must keep walking the queue until
            # until_hour_et or the queue is empty — that is the drain contract.
            if until_hour_et is None and stagnant >= STAGNANT_BATCH_LIMIT:
                stop_why = "stagnant"
                break

            if sleep_s > 0:
                time.sleep(float(sleep_s))
    finally:
        release_label_lock()

    board = write_overnight_board()
    return {
        "ok": True,
        "batches": n,
        "results": results,
        "processed_sessions": sorted(processed),
        "processed_n": len(processed),
        "stop_why": stop_why,
        "prepared": prep,
        "board": board.get("day_et"),
        "help_asks_now": board.get("help_asks_now"),
        "coverage": board.get("coverage"),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Continuous verdict multichannel backfill")
    p.add_argument("--batch", type=int, default=2, help="Sessions per multichannel pass")
    p.add_argument("--max-batches", type=int, default=None)
    p.add_argument("--hop-s", type=float, default=5.0)
    p.add_argument("--require-pause", action="store_true", help="Stop when capture_pause clears")
    p.add_argument(
        "--until-hour-et",
        type=int,
        default=None,
        help="Stop when local ET hour >= this (overnight use 6)",
    )
    p.add_argument("--sleep-s", type=float, default=2.0)
    p.add_argument("--trigger", type=str, default="backfill")
    args = p.parse_args(argv)
    out = run_batches(
        batch=int(args.batch),
        max_batches=args.max_batches,
        hop_s=float(args.hop_s),
        require_pause=bool(args.require_pause),
        until_hour_et=args.until_hour_et,
        sleep_s=float(args.sleep_s),
        trigger=str(args.trigger),
    )
    print(json.dumps({k: out[k] for k in out if k != "results"}, indent=2, default=str))
    return 0 if out.get("ok") is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
