"""Rebuild EPISODE_HUMAN_FRAMES.json from key.jsonl You rows after a wipe.

  python -m tools.windows_lab.farm_rebuild_human_frames
  python -m tools.windows_lab.farm_rebuild_human_frames --dry-run
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .coverage_farm import farm_label_dir
from .farm_episode_viewer import (
    _human_frames_path,
    _load_human_frames,
    _verdict_key,
    _write_human_frames,
    auto_drop_guides_from_vision,
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _label_from_row(row: dict[str, Any]) -> str | None:
    bucket = str(row.get("bucket") or "")
    kind = str(row.get("kind") or "")
    note = str(row.get("note") or row.get("human_note") or "").lower()
    if "drop" in note and "you mark: drop" in note:
        return "drop"
    if bucket == "paid_ad" or kind == "you_cut" or "mute" in note:
        return "mute"
    if bucket.startswith("program") or "keep" in note:
        return "keep"
    return None


def rebuild_from_key(*, dry_run: bool = False, also_auto_drop: bool = True) -> dict[str, Any]:
    label = farm_label_dir()
    key_path = label / "key.jsonl"
    rows = [json.loads(l) for l in key_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    sessions: dict[str, dict[str, str]] = {}
    done: dict[str, dict[str, Any]] = {}
    used = 0
    for row in rows:
        if str(row.get("source") or "") != "human":
            continue
        locked = str(row.get("locked_from") or "")
        if locked not in {"episode_you", "farm_human", "label_aid_boundary"}:
            continue
        session = str(row.get("session") or "")
        if not session:
            continue
        try:
            t0 = float(row["t0"])
            t1 = float(row["t1"])
        except (KeyError, TypeError, ValueError):
            continue
        if t1 <= t0:
            continue
        lab = _label_from_row(row)
        if lab not in {"keep", "mute", "drop"}:
            continue
        used += 1
        marks = sessions.setdefault(session, {})
        # Stamp hop seconds across the range (inclusive start, exclusive end).
        start = int(math.floor(t0 + 1e-9))
        end = int(math.ceil(t1 - 1e-9))
        if end <= start:
            end = start + 1
        for t in range(start, end):
            marks[f"{t:g}"] = lab
        dk = _verdict_key(session, t0, t1)
        done[dk] = {
            "session": session,
            "t0": t0,
            "t1": t1,
            "utc": str(row.get("episode_you_utc") or _now()),
            "source": "rebuild_from_key",
            "label": lab,
        }

    # Keep any still-present marks the wipe left behind.
    cur = _load_human_frames()
    for sess, marks in (cur.get("sessions") or {}).items():
        if not isinstance(marks, dict):
            continue
        merged = sessions.setdefault(str(sess), {})
        for k, v in marks.items():
            if v in {"keep", "mute", "drop"} and k not in merged:
                merged[str(k)] = v
    for dk, rec in (cur.get("done") or {}).items():
        if dk not in done and isinstance(rec, dict):
            done[dk] = rec

    blob = {
        "sessions": sessions,
        "cuts": dict(cur.get("cuts") or {}),
        "done": done,
        "updated_utc": _now(),
        "rebuilt_from_key_utc": _now(),
        "rebuilt_key_rows": used,
    }
    out: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "key_human_rows_used": used,
        "sessions": len(sessions),
        "mark_cells": sum(len(m) for m in sessions.values()),
        "done": len(done),
        "path": str(_human_frames_path()),
    }
    if not dry_run:
        _write_human_frames(blob)
        if also_auto_drop:
            out["auto_drop"] = auto_drop_guides_from_vision(dry_run=False)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rebuild You marks from key.jsonl")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-auto-drop", action="store_true")
    args = p.parse_args(argv)
    out = rebuild_from_key(dry_run=bool(args.dry_run), also_auto_drop=not args.no_auto_drop)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
