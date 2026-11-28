"""Open US NEWS children on dual fleet via section route (not search)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone

from .config import ensure_data_layout
from .instances import get_instance, launch_bluestacks, connect_adb, wait_for_adb, list_running_engines
from .streamers_nav import (
    observe,
    run_atom,
    atom_keyevent_open,
    atom_rematchimize,
)
from .streamers_recover import snapshot, rematchimize_player


def _open_news_child(instance_id: str, child: str, *, root) -> dict:
    inst = get_instance(instance_id, root)
    launch_bluestacks(inst, launch_app=True)
    connect_adb(inst)
    if not wait_for_adb(inst, seconds=45):
        return {"ok": False, "error": "adb_not_ready", "instance_id": instance_id}
    traj = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "_"
        + uuid.uuid4().hex[:6]
        + "_news"
    )
    steps = []
    state: dict = {}
    obs = observe(inst, root=root, traj_id=traj, step=0, tag="start")
    steps.append({"place": obs.get("place"), "texts": (obs.get("texts_head") or [])[:12]})

    for i, atom in enumerate(
        [
            {"op": "ensure_guide", "need_us_sports": False},
            {"op": "tap_all_channels"},
            {"op": "open_section", "section": "US NEWS", "optional": False},
            {
                "op": "open_row",
                "match": child,
                "prefer": [child, child.replace("US: ", ""), child.split()[-1]],
                "reject": ["FOX SPORTS", "FOX SOCCER", "HLN", "CNBC"],
                "avoid_substr": ["SPORTS", "SOCCER", "("],
                "require_sports_parent": False,
            },
            {"op": "keyevent_open"},
        ],
        start=1,
    ):
        obs = observe(inst, root=root, traj_id=traj, step=i, tag=f"pre_{atom['op']}")
        result = run_atom(
            str(atom["op"]),
            inst,
            obs,
            atom,
            root=root,
            traj_id=traj,
            step=i,
            state=state,
        )
        time.sleep(0.4)
        after = observe(inst, root=root, traj_id=traj, step=i, tag=f"post_{atom['op']}")
        steps.append(
            {
                "op": atom["op"],
                "ok": bool(result.get("ok")),
                "chosen": result.get("chosen"),
                "place_after": after.get("place"),
                "lesson": result.get("lesson"),
                "error": result.get("error"),
            }
        )
        if not result.get("ok") and atom["op"] not in {"tap_all_channels"}:
            # soft-continue tap_all; hard-fail others
            if atom.get("optional"):
                continue
            return {
                "ok": False,
                "instance_id": instance_id,
                "child": child,
                "steps": steps,
                "traj_id": traj,
            }
        obs = after

    # If still on guide, rematchimize / dpad
    place = obs.get("place")
    if place not in {"player", "player_chrome", "player_fullscreen", "player_or_blank"}:
        atom_keyevent_open(inst)
        time.sleep(1.2)
        rematchimize_player(inst)
        time.sleep(1.0)
        obs = observe(inst, root=root, traj_id=traj, step=99, tag="post_force_open")
        steps.append({"op": "force_open", "place_after": obs.get("place")})

    snap = snapshot(instance_id, take_frame=True)
    ok = str(snap.get("kind") or "") in {
        "player_chrome",
        "player_fullscreen",
        "player_or_blank",
    } or obs.get("place") in {
        "player",
        "player_chrome",
        "player_fullscreen",
        "player_or_blank",
    }
    return {
        "ok": ok,
        "instance_id": instance_id,
        "child": child,
        "final_place": obs.get("place"),
        "final_kind": snap.get("kind"),
        "frame": snap.get("frame"),
        "steps": steps,
        "traj_id": traj,
    }


def main() -> int:
    root = ensure_data_layout()
    print("engines", list_running_engines(), flush=True)
    fox = _open_news_child("Nougat32", "US: FOX NEWS", root=root)
    print("FOX", json.dumps({k: fox.get(k) for k in ("ok", "final_kind", "final_place", "child")}, default=str), flush=True)
    for s in fox.get("steps") or []:
        print("  ", s.get("op"), "ok=", s.get("ok"), "chosen=", s.get("chosen"), "place=", s.get("place_after"), flush=True)

    cnn = _open_news_child("Nougat32_1", "US: CNN", root=root)
    print("CNN", json.dumps({k: cnn.get(k) for k in ("ok", "final_kind", "final_place", "child")}, default=str), flush=True)
    for s in cnn.get("steps") or []:
        print("  ", s.get("op"), "ok=", s.get("ok"), "chosen=", s.get("chosen"), "place=", s.get("place_after"), flush=True)

    out = {"fox": fox, "cnn": cnn, "engines": list_running_engines()}
    path = root / "work" / "teach_atoms" / "fox_cnn_us_news.json"
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print("WROTE", path, flush=True)
    return 0 if fox.get("ok") and cnn.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
