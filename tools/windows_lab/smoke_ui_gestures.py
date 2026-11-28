"""Thin booth smoke for UI gesture denylist (live ADB).

Requires booth already held. Does not enable rematchimize longpress.

  python -m tools.windows_lab.capture_pause on --booth --why "gesture smoke"
  python -m tools.windows_lab.smoke_ui_gestures --instances Nougat32,Nougat32_1
  python -m tools.windows_lab.capture_pause off
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .capture_pause import booth_held, is_paused
from .config import ensure_data_layout
from .instances import connect_adb, get_instance, wait_for_adb
from .streamers_recover import (
    FORBIDDEN_ADB_KEYEVENTS,
    classify,
    rematchimize_longpress_enabled,
    snapshot,
    _fix_power_dialog,
)
from .ui_dump import dump_ui_soft


def _assert_booth() -> dict[str, Any]:
    if not booth_held():
        raise SystemExit("booth required — capture_pause on --booth first")
    return is_paused()


def smoke_instance(iid: str) -> dict[str, Any]:
    root = ensure_data_layout()
    probe = root / "work" / "gesture_smoke"
    probe.mkdir(parents=True, exist_ok=True)
    inst = get_instance(iid)
    connect_adb(inst)
    wait_for_adb(inst, seconds=25)
    snap = snapshot(iid, take_frame=True)
    kind = str(snap.get("kind") or "")
    texts = list(snap.get("texts") or [])
    fw = snap.get("frame_watch") if isinstance(snap.get("frame_watch"), dict) else {}
    out: dict[str, Any] = {
        "instance_id": iid,
        "kind": kind,
        "texts_head": texts[:8],
        "frame_verdict": fw.get("verdict"),
        "longpress_enabled": rematchimize_longpress_enabled(),
    }
    if kind == "power_dialog":
        _fix_power_dialog(inst, snap, probe)
        snap2 = snapshot(iid, take_frame=True)
        out["power_dismissed_to"] = snap2.get("kind")
        if snap2.get("kind") == "power_dialog":
            out["ok"] = False
            out["error"] = "power_dialog_persisted"
            return out
        kind = str(snap2.get("kind") or "")
        texts = list(snap2.get("texts") or [])
        fw = snap2.get("frame_watch") if isinstance(snap2.get("frame_watch"), dict) else {}
        out["frame_verdict"] = fw.get("verdict")
    # Soft dump must yield real nodes when not fullscreen-empty.
    try:
        el = dump_ui_soft(inst, probe / f"{iid}.xml", tries=2, caller="gesture_smoke")
        n_text = [
            (n.attrib.get("text") or "").strip()
            for n in el.iter("node")
            if (n.attrib.get("text") or "").strip()
        ]
        out["soft_texts"] = len(n_text)
        out["soft_head"] = n_text[:8]
        dump_failed = n_text == ["DUMP_FAILED"] or not n_text
        playing = str(fw.get("verdict") or "") in {
            "likely_playing",
            "ok",
            "player",
        } or "ar.tvplayer" in str(snap.get("activity") or "")
        if dump_failed and playing:
            # Fullscreen player often dumps empty — do not Back; treat as picture-ok.
            out["ok"] = True
            out["note"] = "dump_dead_fullscreen_player_ok"
            out["forbidden_keyevents"] = sorted(FORBIDDEN_ADB_KEYEVENTS)
            return out
        if dump_failed:
            out["ok"] = False
            out["error"] = "dump_dead"
            return out
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = f"soft_dump:{exc}"
        return out

    # Re-classify from soft head — must not invent power sheet from Humana ads alone.
    rekind = classify(list(out.get("soft_head") or texts))
    out["reclassify"] = rekind
    if rekind == "power_dialog" and "Power off" not in texts and "Restart" not in texts:
        out["ok"] = False
        out["error"] = "false_power_dialog"
        return out

    out["ok"] = True
    out["forbidden_keyevents"] = sorted(FORBIDDEN_ADB_KEYEVENTS)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--instances",
        default="Nougat32,Nougat32_1",
        help="Comma-separated BlueStacks instance ids",
    )
    args = ap.parse_args(argv)
    _assert_booth()
    # Hard contract for smoke: longpress stays off.
    os.environ["OHUSH_REMATCHIMIZE_LONGPRESS"] = "0"
    results = []
    ok_all = True
    for iid in [x.strip() for x in str(args.instances).split(",") if x.strip()]:
        row = smoke_instance(iid)
        results.append(row)
        ok_all = ok_all and bool(row.get("ok"))
        print(json.dumps(row, indent=2, default=str))
    summary = {"ok": ok_all, "n": len(results), "longpress_enabled": rematchimize_longpress_enabled()}
    print(json.dumps(summary, indent=2))
    return 0 if ok_all else 2


if __name__ == "__main__":
    sys.exit(main())
