"""Modular capture → Lab-1 analyze pipeline (fleet-shaped).

Stages (each callable alone or as a command verb):
  1. open_channel   — tune Streamers to channel_id on an instance
  2. capture        — record N minutes (no retune; channel already open)
  3. close_capture  — ensure lock released / optional stop player
  4. analyze_lab1   — ALWAYS runs on the orchestrator Lab (even if capture
                      machine_id is a Server). QA + capacity ledger.
  5. next           — pick next channel and repeat

Micro rehearsal proves the orchestrator can sequence these with different
channels in order.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .fleet_label_capacity import record_label_session
from .fleet_node import machine_id

DEFAULT_CHANNELS = ("CNN_US", "FOX_NEWS_US")
DEFAULT_INSTANCE = "Nougat32"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(root: Path, row: dict[str, Any]) -> None:
    path = ensure_data_layout(root) / "work" / "logs" / "fleet_pipeline.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _ensure_nav_ready(instance_id: str, *, root: Path | None = None) -> dict[str, Any]:
    """Reset dump circuit / relaunch Streamers so route nav can dump UI."""
    from .instances import adb, get_instance, launch_bluestacks, wait_for_adb
    from .ui_dump import _load_state, _save_state, get_circuit

    steps: list[dict[str, Any]] = []
    # Never launchApp / BACK over a live take or green hold (P1 thrash).
    try:
        from .adb_gate import refuse_mutate

        why = refuse_mutate(instance_id, root=root, op="nav_ready")
        if why:
            return {
                "ok": False,
                "skipped": True,
                "reason": why,
                "steps": [{"step": "skip_nav_ready", "reason": why}],
            }
    except Exception:
        pass
    try:
        from .fleet_clash import refuse_if_live_capture

        blocked = refuse_if_live_capture(
            instance_id, root=root, caller="fleet_pipeline._ensure_nav_ready"
        )
        if blocked:
            return {
                "ok": False,
                "skipped": True,
                "reason": "live_capture_lock",
                "steps": [{"step": "skip_nav_ready", "reason": "live_capture_lock"}],
                "clash": blocked,
            }
    except Exception:
        pass
    inst = get_instance(instance_id, root)
    # launchApp is refused when already running; still wait for ADB then continue
    # BACK only when refuse_mutate / live-capture gates above passed (intentional nav).
    launched = launch_bluestacks(inst, launch_app=True)
    steps.append({"launch": launched})
    wait_for_adb(inst, seconds=60 if not launched.get("skipped") else 20)
    circ = get_circuit(inst, root)
    steps.append({"circuit_before": circ})
    if str(circ.get("circuit") or "") == "open" or int(circ.get("streak") or 0) > 5:
        st = _load_state(root)
        row = (st.get("instances") or {}).setdefault(instance_id, {})
        row.update({"streak": 0, "circuit": "closed", "last_reason": "fleet_pipeline_reset"})
        _save_state(st, root)
        steps.append({"circuit_reset": True})
    # Fullscreen player dumps empty — ONE back to guide, then re-dump (do not spam back).
    from .ui_dump import dump_ui_soft

    dest = ensure_data_layout(root) / "work" / f"fleet_nav_{instance_id}.xml"

    def _text_count() -> int:
        try:
            el = dump_ui_soft(inst, dest, root=root, caller="fleet_pipeline", tries=1)
            return sum(
                1
                for node in el.iter("node")
                if (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
            )
        except Exception:  # noqa: BLE001
            return 0

    n = _text_count()
    steps.append({"dump_texts": n})
    if n < 5:
        steps.append({"action": "back_once_from_fullscreen"})
        adb(inst, ["shell", "input", "keyevent", "4"], timeout=10)
        time.sleep(2.5)
        st = _load_state(root)
        row = (st.get("instances") or {}).setdefault(instance_id, {})
        row.update({"streak": 0, "circuit": "closed", "last_reason": "fleet_pipeline_back"})
        _save_state(st, root)
        n2 = _text_count()
        steps.append({"dump_texts_after_back": n2})
        if n2 < 5:
            # Last resort: explicit MainActivity + one more back.
            adb(
                inst,
                ["shell", "am", "start", "-n", "ar.tvplayer.tv/ar.tvplayer.tv.ui.MainActivity"],
                timeout=20,
            )
            time.sleep(3.0)
            adb(inst, ["shell", "input", "keyevent", "4"], timeout=10)
            time.sleep(2.0)
            steps.append({"dump_texts_final": _text_count()})
    # Deep in one section's channel rows (US: …) — Back toward genre rail so
    # FOX NEWS / ESPN routes can find US NEWS / US SPORTS parents.
    try:
        from .ui_dump import dump_ui_soft as _dump
        from .streamers_nav import _inside_section_channel_list, _texts

        el = _dump(inst, dest, root=root, caller="fleet_pipeline_sec", tries=1)
        texts = _texts(el)
        if _inside_section_channel_list(texts):
            steps.append({"action": "back_out_section_channels", "us_colon": sum(1 for t in texts if str(t).startswith("US:"))})
            for _ in range(4):
                adb(inst, ["shell", "input", "keyevent", "4"], timeout=10)
                time.sleep(0.8)
                el = _dump(inst, dest, root=root, caller="fleet_pipeline_sec", tries=1)
                texts = _texts(el)
                if not _inside_section_channel_list(texts):
                    break
            steps.append({"texts_after_section_back": texts[:12]})
            st = _load_state(root)
            row = (st.get("instances") or {}).setdefault(instance_id, {})
            row.update({"streak": 0, "circuit": "closed", "last_reason": "fleet_pipeline_section_back"})
            _save_state(st, root)
    except Exception as exc:  # noqa: BLE001
        steps.append({"section_back_error": str(exc)})
    return {"ok": True, "steps": steps}


def open_channel(
    channel_id: str,
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
) -> dict[str, Any]:
    """Open a known Streamers shortcut/route on the instance."""
    root = ensure_data_layout(root)
    from .streamers_open import open_shortcut

    t0 = time.monotonic()
    ready = _ensure_nav_ready(instance_id, root=root)

    def _clear_circuit() -> None:
        from .ui_dump import _load_state, _save_state

        st = _load_state(root)
        row = (st.get("instances") or {}).setdefault(instance_id, {})
        row.update({"streak": 0, "circuit": "closed", "last_reason": "pre_open_shortcut"})
        _save_state(st, root)

    _clear_circuit()
    opened = open_shortcut(channel_id, instance_id=instance_id, root=root)
    # One retry after dump_dead / sparse UI.
    if (not opened.get("ok")) or opened.get("error") in {"dump_dead", "empty_hierarchy"} or opened.get(
        "final_place"
    ) == "dump_dead":
        ready2 = _ensure_nav_ready(instance_id, root=root)
        _clear_circuit()
        opened = open_shortcut(channel_id, instance_id=instance_id, root=root)
        ready = {"first": ready, "retry": ready2}
    place = str(opened.get("final_place") or opened.get("place") or "")
    # Tiny-preview guide is not a successful open for capture.
    guideish = place in {"section_grid", "guide", "guide_rail", "guide_like"}
    ok = bool(opened.get("ok", True)) and not opened.get("error") and not guideish
    out = {
        "stage": "open_channel",
        "ok": ok,
        "channel_id": channel_id,
        "instance_id": instance_id,
        "seconds": round(time.monotonic() - t0, 1),
        "ready": ready,
        "open": opened,
        "final_place": place or None,
        "utc": _now(),
        "capture_machine_id": machine_id(root),
    }
    if guideish:
        out["error"] = "not_fullscreen"
    _log(root, out)
    return out


def capture_minutes(
    channel_id: str,
    *,
    minutes: float = 5.0,
    instance_id: str = DEFAULT_INSTANCE,
    media: str = "av",
    root: Path | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Record already-open channel (``apply_channel=False``). Blocks until done."""
    root = ensure_data_layout(root)
    from .session_capture import start_session

    t0 = time.monotonic()
    result = start_session(
        source_kind="streamers",
        channel_id=channel_id,
        minutes=float(minutes),
        media=media,
        instance_id=instance_id,
        apply_channel=False,
        root=root,
        job_id=job_id or f"fleet_micro_{channel_id}_{int(time.time())}",
    )
    out = {
        "stage": "capture",
        "ok": bool(result.get("ok")),
        "channel_id": channel_id,
        "instance_id": instance_id,
        "minutes": minutes,
        "seconds": round(time.monotonic() - t0, 1),
        "session_id": result.get("session_id"),
        "session_dir": result.get("session_dir"),
        "error": result.get("error"),
        "utc": _now(),
        "capture_machine_id": machine_id(root),
        "result": {
            k: result.get(k)
            for k in ("session_id", "session_dir", "chunk_count", "ok", "error")
            if k in result
        },
    }
    _log(root, out)
    return out


def close_capture(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    session_id: str | None = None,
    stop_player: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Ensure lock is clear after a take; optionally stop BlueStacks."""
    root = ensure_data_layout(root)
    from .locks import get_lock, release

    lock = get_lock("streamers", instance_id, root=root)
    released = False
    if lock:
        # Only release if it matches this session (or no session filter).
        sid = str(lock.get("session_id") or "")
        if not session_id or sid == session_id or session_id in sid:
            release("streamers", instance_id, root=root)
            released = True
    stopped = None
    if stop_player:
        from .instances import stop_bluestacks

        stopped = stop_bluestacks(instance_id, hard=True, root=root)
    out = {
        "stage": "close_capture",
        "ok": get_lock("streamers", instance_id, root=root) is None,
        "instance_id": instance_id,
        "session_id": session_id,
        "released": released,
        "had_lock": bool(lock),
        "stop_player": stopped,
        "utc": _now(),
    }
    _log(root, out)
    return out


def analyze_on_lab1(
    session_dir: str | Path,
    *,
    capture_machine_id: str | None = None,
    channel_id: str | None = None,
    capture_minutes: float | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Always analyze on this Lab (orchestrator). Capture may have been remote."""
    root = ensure_data_layout(root)
    t0 = time.monotonic()
    sdir = Path(session_dir)
    if not sdir.is_dir():
        out = {"stage": "analyze_lab1", "ok": False, "error": f"missing_session_dir:{sdir}"}
        _log(root, out)
        return out

    wavs = sorted(sdir.glob("*.wav")) + sorted((sdir / "chunks").glob("*.wav") if (sdir / "chunks").is_dir() else [])
    if not wavs:
        # stills+audio layout often uses chunk_*.wav in session root
        wavs = sorted(sdir.rglob("*.wav"))
    if not wavs:
        out = {
            "stage": "analyze_lab1",
            "ok": False,
            "error": "no_wav",
            "session_dir": str(sdir),
        }
        _log(root, out)
        return out

    from .analyze import analyze_file

    primary = wavs[0]
    analysis = analyze_file(primary, features=True)
    wall = time.monotonic() - t0
    cap_min = capture_minutes
    if cap_min is None:
        try:
            meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
            cap_min = float(meta.get("requested_minutes") or 0) or None
            channel_id = channel_id or meta.get("channel_id")
            capture_machine_id = capture_machine_id or meta.get("node_id") or meta.get("capture_machine_id")
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass

    capacity = record_label_session(
        session_id=sdir.name,
        capture_minutes=float(cap_min or 0) or None,
        label_wall_sec=wall,
        clips=1,
        machine=machine_id(root),
        root=root,
        extra={
            "kind": "fleet_pipeline_analyze",
            "capture_machine_id": capture_machine_id,
            "channel_id": channel_id,
            "wav": str(primary),
        },
    )

    receipt = {
        "stage": "analyze_lab1",
        "ok": True,
        "utc": _now(),
        "analyzer_machine_id": machine_id(root),
        "capture_machine_id": capture_machine_id,
        "channel_id": channel_id,
        "session_dir": str(sdir),
        "wav": str(primary),
        "seconds": round(wall, 1),
        "qa_ok": (analysis.get("qa") or {}).get("ok")
        if isinstance(analysis.get("qa"), dict)
        else None,
        "analysis_path_keys": list(analysis.keys()),
        "capacity": capacity.get("rollup"),
    }
    # Persist analysis next to take so remote captures get Lab-1 stamp.
    stamp = sdir / "lab1_analyze.json"
    stamp.write_text(
        json.dumps({"receipt": receipt, "analysis": analysis}, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    receipt["stamp"] = str(stamp)
    _log(root, receipt)
    return receipt


def run_one(
    channel_id: str,
    *,
    minutes: float = 5.0,
    instance_id: str = DEFAULT_INSTANCE,
    stop_player_after: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """open → capture → close → analyze_lab1 for one channel."""
    root = ensure_data_layout(root)
    stages: list[dict[str, Any]] = []
    opened = open_channel(channel_id, instance_id=instance_id, root=root)
    stages.append(opened)
    if not opened.get("ok"):
        return {"ok": False, "channel_id": channel_id, "stages": stages, "failed_at": "open_channel"}

    # Brief settle so picture is live before audio/stills.
    time.sleep(5.0)

    cap = capture_minutes(
        channel_id,
        minutes=minutes,
        instance_id=instance_id,
        root=root,
    )
    stages.append(cap)
    if not cap.get("ok"):
        close_capture(instance_id=instance_id, session_id=cap.get("session_id"), root=root)
        return {"ok": False, "channel_id": channel_id, "stages": stages, "failed_at": "capture"}

    closed = close_capture(
        instance_id=instance_id,
        session_id=cap.get("session_id"),
        stop_player=stop_player_after,
        root=root,
    )
    stages.append(closed)

    analyzed = analyze_on_lab1(
        cap.get("session_dir") or "",
        capture_machine_id=str(cap.get("capture_machine_id") or machine_id(root)),
        channel_id=channel_id,
        capture_minutes=minutes,
        root=root,
    )
    stages.append(analyzed)
    ok = bool(analyzed.get("ok"))
    return {
        "ok": ok,
        "channel_id": channel_id,
        "session_id": cap.get("session_id"),
        "session_dir": cap.get("session_dir"),
        "stages": stages,
        "failed_at": None if ok else "analyze_lab1",
    }


def run_rehearsal(
    channels: list[str] | tuple[str, ...] | None = None,
    *,
    minutes: float = 5.0,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
) -> dict[str, Any]:
    """Sequential multi-channel micro proof for the orchestrator."""
    root = ensure_data_layout(root)
    chans = list(channels or DEFAULT_CHANNELS)
    runs: list[dict[str, Any]] = []
    t0 = time.monotonic()
    for i, ch in enumerate(chans):
        row = run_one(
            ch,
            minutes=minutes,
            instance_id=instance_id,
            stop_player_after=False,
            root=root,
        )
        row["index"] = i
        runs.append(row)
        if not row.get("ok"):
            break
    out = {
        "ok": all(r.get("ok") for r in runs) and len(runs) == len(chans),
        "utc": _now(),
        "analyzer_machine_id": machine_id(root),
        "instance_id": instance_id,
        "minutes_each": minutes,
        "channels": chans,
        "completed": len([r for r in runs if r.get("ok")]),
        "wall_sec": round(time.monotonic() - t0, 1),
        "runs": runs,
    }
    board = ensure_data_layout(root) / "indexes" / "FLEET_PIPELINE.md"
    lines = [
        "# Fleet pipeline micro rehearsal",
        "",
        f"utc: `{out['utc']}`",
        f"ok: **{out['ok']}**",
        f"channels: {', '.join(chans)}",
        f"minutes_each: {minutes}",
        f"completed: {out['completed']}/{len(chans)}",
        f"wall_sec: {out['wall_sec']}",
        "",
        "## Runs",
        "",
    ]
    for r in runs:
        lines.append(
            f"- `{r.get('channel_id')}` ok={r.get('ok')} session=`{r.get('session_id')}` "
            f"failed_at={r.get('failed_at')}"
        )
    board.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out["board"] = str(board)
    _log(root, {"stage": "rehearsal_summary", **{k: out[k] for k in out if k != "runs"}, "runs_n": len(runs)})
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Fleet modular capture→analyze pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    o = sub.add_parser("open", help="Open a channel")
    o.add_argument("--channel", required=True)
    o.add_argument("--instance", default=DEFAULT_INSTANCE)

    c = sub.add_parser("capture", help="Capture N minutes on open channel")
    c.add_argument("--channel", required=True)
    c.add_argument("--minutes", type=float, default=5.0)
    c.add_argument("--instance", default=DEFAULT_INSTANCE)

    a = sub.add_parser("analyze", help="Lab-1 analyze a session dir")
    a.add_argument("--session-dir", required=True)
    a.add_argument("--channel", default="")
    a.add_argument("--capture-machine", default="")
    a.add_argument("--minutes", type=float, default=None)

    r = sub.add_parser("rehearse", help="open→capture→analyze for multiple channels")
    r.add_argument("--channels", default=",".join(DEFAULT_CHANNELS))
    r.add_argument("--minutes", type=float, default=5.0)
    r.add_argument("--instance", default=DEFAULT_INSTANCE)

    one = sub.add_parser("one", help="Single channel full cycle")
    one.add_argument("--channel", required=True)
    one.add_argument("--minutes", type=float, default=5.0)
    one.add_argument("--instance", default=DEFAULT_INSTANCE)

    args = p.parse_args(argv)
    if args.cmd == "open":
        print(json.dumps(open_channel(args.channel, instance_id=args.instance), indent=2, default=str))
        return 0
    if args.cmd == "capture":
        print(
            json.dumps(
                capture_minutes(args.channel, minutes=args.minutes, instance_id=args.instance),
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "analyze":
        print(
            json.dumps(
                analyze_on_lab1(
                    args.session_dir,
                    capture_machine_id=args.capture_machine or None,
                    channel_id=args.channel or None,
                    capture_minutes=args.minutes,
                ),
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "one":
        out = run_one(args.channel, minutes=args.minutes, instance_id=args.instance)
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 1
    chans = [c.strip() for c in str(args.channels).split(",") if c.strip()]
    out = run_rehearsal(chans, minutes=args.minutes, instance_id=args.instance)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
