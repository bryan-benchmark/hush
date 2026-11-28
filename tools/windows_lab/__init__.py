"""OHush Windows Data Lab — local worker helpers.

Bounded CLI tools for inventory, ingest, analyze, and health.
Does not modify Universal baselines, holdouts, or playback mute policy.

``NODE_ID`` resolves from ``C:\\OHushData\\farm\\node.json`` (Lab 1 default:
``hush-lab-1``). Legacy alias ``ohush-win-01`` is remapped.
"""

from __future__ import annotations

__version__ = "0.2.0"


def _resolve_node_id() -> str:
    try:
        from .fleet_node import machine_id

        return machine_id()
    except Exception:  # noqa: BLE001 — never break import of the package
        return "hush-lab-1"


NODE_ID = _resolve_node_id()
