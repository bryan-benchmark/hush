"""Per-machine identity for the Hush fleet.

Lab 1 / Lab 2 / Servers each keep ``C:\\OHushData\\farm\\node.json``.
Orchestrator and agents key every heartbeat, command, and receipt on ``machine_id``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir

NODE_FILE = "node.json"
DEFAULT_MACHINE_ID = "hush-lab-1"
LEGACY_NODE_ID = "ohush-win-01"

ROLE_ORCHESTRATOR = "orchestrator"
ROLE_CAPTURE = "capture"
ROLE_LABEL = "label"
KNOWN_ROLES = frozenset({ROLE_ORCHESTRATOR, ROLE_CAPTURE, ROLE_LABEL})

_LAB1_DEFAULT: dict[str, Any] = {
    "machine_id": DEFAULT_MACHINE_ID,
    "display_name": "Hush Lab 1",
    "roles": [ROLE_ORCHESTRATOR, ROLE_CAPTURE, ROLE_LABEL],
    "max_streams": 2,
    "label_gpu_allowed": True,
    "firebase_project": "hushdev",
}


def node_path(root: Path | None = None) -> Path:
    return farm_dir(root) / NODE_FILE


def default_node_config() -> dict[str, Any]:
    return dict(_LAB1_DEFAULT)


def _normalize(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_node_config()
    if not raw:
        return base
    out = dict(base)
    mid = str(raw.get("machine_id") or "").strip()
    if mid:
        out["machine_id"] = DEFAULT_MACHINE_ID if mid == LEGACY_NODE_ID else mid
    if raw.get("display_name"):
        out["display_name"] = str(raw["display_name"]).strip()
    roles_in = raw.get("roles")
    if isinstance(roles_in, list) and roles_in:
        roles = [str(r).strip().lower() for r in roles_in if str(r).strip()]
        roles = [r for r in roles if r in KNOWN_ROLES]
        if roles:
            out["roles"] = roles
    if "max_streams" in raw:
        try:
            out["max_streams"] = max(0, int(raw["max_streams"]))
        except (TypeError, ValueError):
            pass
    if "label_gpu_allowed" in raw:
        out["label_gpu_allowed"] = bool(raw["label_gpu_allowed"])
    if raw.get("firebase_project"):
        out["firebase_project"] = str(raw["firebase_project"]).strip()
    env_id = os.environ.get("OHUSH_MACHINE_ID", "").strip()
    if env_id:
        out["machine_id"] = env_id
    return out


def load_node(root: Path | None = None) -> dict[str, Any]:
    """Load node.json (or Lab 1 defaults). Does not write."""
    path = node_path(root)
    if not path.is_file():
        return _normalize(None)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _normalize(None)
    if not isinstance(raw, dict):
        return _normalize(None)
    return _normalize(raw)


def ensure_node(root: Path | None = None, *, write_if_missing: bool = True) -> dict[str, Any]:
    """Return node config; create Lab 1 defaults on disk when missing."""
    ensure_data_layout(root)
    path = node_path(root)
    if path.is_file():
        return load_node(root)
    cfg = default_node_config()
    if write_if_missing:
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return dict(cfg)


def machine_id(root: Path | None = None) -> str:
    return str(load_node(root).get("machine_id") or DEFAULT_MACHINE_ID)


def node_roles(root: Path | None = None) -> list[str]:
    roles = load_node(root).get("roles") or []
    return [str(r) for r in roles]


def has_role(role: str, root: Path | None = None) -> bool:
    return str(role).strip().lower() in {r.lower() for r in node_roles(root)}


def is_orchestrator(root: Path | None = None) -> bool:
    return has_role(ROLE_ORCHESTRATOR, root)


def can_capture(root: Path | None = None) -> bool:
    return has_role(ROLE_CAPTURE, root)


def can_label(root: Path | None = None) -> bool:
    cfg = load_node(root)
    if not has_role(ROLE_LABEL, root):
        return False
    return bool(cfg.get("label_gpu_allowed", True))
