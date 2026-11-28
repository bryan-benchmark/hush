"""Fleet daypart policy — configurable capture vs label windows.

Hierarchy (locked):
- **Always-record** outside the label window (see ``record_policy``). Escaping
  that pattern (pause / booth / record-off) requires the owner password.
- **Label nodes** (Lab 1 / Lab 2 with role ``label``): during the overnight label
  window, stop captures and run labelling until backlog is done **or** the
  window ends (whichever first). Live sports may preempt.
- **Capture-only nodes** (Servers): never enter label mode. They stay on the
  capture schedule 24/7; Lab 1 orchestrator remotes channel on/off via the
  Firebase command bus (no RDP required for routine ops).

Defaults (ET, easy to change in ``C:\\OHushData\\farm\\daypart.json``):
  label_start_hour_et = 2
  label_end_hour_et   = 6
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ensure_data_layout, farm_dir
from .fleet_node import can_capture, can_label, load_node

ET = ZoneInfo("America/New_York")
DAYPART_FILE = "daypart.json"

# Defaults — override in daypart.json without code changes.
DEFAULTS: dict[str, Any] = {
    "timezone": "America/New_York",
    "label_start_hour_et": 2,
    "label_end_hour_et": 6,
    "live_sports_preempts_label": True,
    # Accounting: rough Lab-1 label throughput for capacity planning.
    "sec_per_clip_est": 7.0,  # measured Lab label burn; override in daypart.json
}


def daypart_path(root: Path | None = None) -> Path:
    return farm_dir(root) / DAYPART_FILE


def ensure_daypart(root: Path | None = None, *, write_if_missing: bool = True) -> dict[str, Any]:
    ensure_data_layout(root)
    path = daypart_path(root)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        out = dict(DEFAULTS)
        out.update({k: v for k, v in raw.items() if k in DEFAULTS or k.endswith("_et")})
        # Normalize hours
        try:
            out["label_start_hour_et"] = int(out["label_start_hour_et"]) % 24
            out["label_end_hour_et"] = int(out["label_end_hour_et"]) % 24
        except (TypeError, ValueError):
            out["label_start_hour_et"] = DEFAULTS["label_start_hour_et"]
            out["label_end_hour_et"] = DEFAULTS["label_end_hour_et"]
        return out
    cfg = dict(DEFAULTS)
    if write_if_missing:
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return cfg


def label_window_hours(root: Path | None = None) -> tuple[int, int]:
    cfg = ensure_daypart(root)
    return int(cfg["label_start_hour_et"]), int(cfg["label_end_hour_et"])


def in_label_window(now: datetime | None = None, *, root: Path | None = None) -> bool:
    """True when local ET hour is inside [start, end) — supports wrap past midnight."""
    start, end = label_window_hours(root)
    local = (now or datetime.now(ET)).astimezone(ET)
    hour = local.hour
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    # Wrap: e.g. 22 → 6
    return hour >= start or hour < end


def node_mode(now: datetime | None = None, *, root: Path | None = None) -> dict[str, Any]:
    """Per-machine mode from roles + daypart.

    Returns keys used by farm_loop / orchestrator:
      mode, do_record, do_label, label_window, why
    """
    cfg = ensure_daypart(root)
    node = load_node(root)
    local = (now or datetime.now(ET)).astimezone(ET)
    overnight = in_label_window(local, root=root)
    start, end = int(cfg["label_start_hour_et"]), int(cfg["label_end_hour_et"])
    label_ok = can_label(root)
    capture_ok = can_capture(root)

    # Capture-only Servers: always capture schedule; zero label time.
    if capture_ok and not label_ok:
        return {
            "mode": "capture_only",
            "local_et": local.isoformat(),
            "do_record": True,
            "do_label": False,
            "label_window": overnight,
            "label_start_hour_et": start,
            "label_end_hour_et": end,
            "machine_id": node.get("machine_id"),
            "roles": node.get("roles"),
            "why": (
                f"capture-only node — no Qwen/VL label capacity; "
                f"record 24/7 (label window {start:02d}:00–{end:02d}:00 ET ignored for this box)"
            ),
        }

    if overnight and label_ok:
        return {
            "mode": "overnight_label",
            "local_et": local.isoformat(),
            "do_record": False,
            "do_label": True,
            "label_window": True,
            "label_start_hour_et": start,
            "label_end_hour_et": end,
            "machine_id": node.get("machine_id"),
            "roles": node.get("roles"),
            "sec_per_clip_est": cfg.get("sec_per_clip_est"),
            "why": (
                f"{start:02d}:00–{end:02d}:00 ET — stop captures on this label node; "
                "run labelling until backlog done or window ends"
            ),
        }

    return {
        "mode": "day_capture",
        "local_et": local.isoformat(),
        "do_record": bool(capture_ok),
        "do_label": False,
        "label_window": False,
        "label_start_hour_et": start,
        "label_end_hour_et": end,
        "machine_id": node.get("machine_id"),
        "roles": node.get("roles"),
        "why": (
            f"Capture outside label window; labelling reserved for "
            f"{start:02d}:00–{end:02d}:00 ET on GPU Labs"
        ),
    }
