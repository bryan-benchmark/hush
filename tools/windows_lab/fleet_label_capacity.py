"""Capture → Lab label-time accounting.

Answers: "how many captures take how much Hush Lab 1 labelling time?"

Ledger: ``indexes/fleet_label_capacity.jsonl``
Rollup: ``indexes/fleet_label_capacity.json``
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .fleet_daypart import ensure_daypart
from .fleet_node import machine_id


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ledger_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "fleet_label_capacity.jsonl"


def rollup_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "fleet_label_capacity.json"


def record_label_session(
    *,
    session_id: str,
    capture_minutes: float | None,
    label_wall_sec: float,
    clips: int | None = None,
    machine: str | None = None,
    root: Path | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one finished labelling pass for capacity math."""
    root = ensure_data_layout(root)
    daypart = ensure_daypart(root)
    row = {
        "utc": _now(),
        "machine_id": machine or machine_id(root),
        "session_id": session_id,
        "capture_minutes": capture_minutes,
        "label_wall_sec": round(float(label_wall_sec), 1),
        "clips": clips,
        "sec_per_clip_est": daypart.get("sec_per_clip_est"),
        **(extra or {}),
    }
    if capture_minutes and float(capture_minutes) > 0:
        row["label_sec_per_capture_min"] = round(
            float(label_wall_sec) / float(capture_minutes), 2
        )
    path = ledger_path(root)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    rollup = rebuild_rollup(root)
    return {"ok": True, "row": row, "rollup": rollup}


def rebuild_rollup(root: Path | None = None) -> dict[str, Any]:
    path = ledger_path(root)
    rows: list[dict[str, Any]] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                rows.append(rec)
    total_cap = 0.0
    total_label = 0.0
    n = 0
    ratios: list[float] = []
    for r in rows:
        try:
            cm = float(r.get("capture_minutes") or 0)
            lw = float(r.get("label_wall_sec") or 0)
        except (TypeError, ValueError):
            continue
        if cm <= 0 or lw <= 0:
            continue
        total_cap += cm
        total_label += lw
        n += 1
        ratios.append(lw / cm)
    avg_ratio = round(sum(ratios) / len(ratios), 2) if ratios else None
    out = {
        "updated_utc": _now(),
        "machine_id": machine_id(root),
        "sessions": n,
        "capture_minutes_total": round(total_cap, 1),
        "label_wall_sec_total": round(total_label, 1),
        "label_wall_hours_total": round(total_label / 3600.0, 2),
        "avg_label_sec_per_capture_min": avg_ratio,
        "meaning": (
            f"On average, 1 minute of capture needs ~{avg_ratio}s of Lab label wall time"
            if avg_ratio
            else "No completed label sessions yet"
        ),
        "label_window": ensure_daypart(root),
    }
    rollup_path(root).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out
