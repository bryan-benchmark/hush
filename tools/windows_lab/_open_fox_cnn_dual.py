"""Booth: open FOX NEWS + CNN on dual fleet and start short captures."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import ensure_data_layout
from .farm_loop import start_on_air_record
from .instances import list_running_engines
from .streamers_open import search_open
from .streamers_recover import rematchimize_player, snapshot
from .instances import get_instance


def _ensure_fullscreen(iid: str) -> dict:
    snap = snapshot(iid, take_frame=True)
    kind = str(snap.get("kind") or "")
    if kind in {"player_chrome", "player_fullscreen", "player_or_blank"}:
        return {"ok": True, "kind": kind, "via": "already"}
    rem = rematchimize_player(get_instance(iid))
    time.sleep(1.2)
    snap2 = snapshot(iid, take_frame=True)
    return {
        "ok": str(snap2.get("kind") or "")
        in {"player_chrome", "player_fullscreen", "player_or_blank"},
        "kind": snap2.get("kind"),
        "rematchimize": rem,
        "frame": snap2.get("frame"),
    }


def main() -> int:
    root = ensure_data_layout()
    print("engines", list_running_engines(), flush=True)

    fox = search_open(query="FOX NEWS", instance_id="Nougat32", root=root)
    print("FOX_OPEN", json.dumps({k: fox.get(k) for k in ("ok", "selected_title", "open_via", "error", "query")}, default=str), flush=True)
    time.sleep(1.0)
    fox_fs = _ensure_fullscreen("Nougat32")
    print("FOX_FS", json.dumps(fox_fs, default=str), flush=True)

    cnn = search_open(query="CNN", instance_id="Nougat32_1", root=root)
    print("CNN_OPEN", json.dumps({k: cnn.get(k) for k in ("ok", "selected_title", "open_via", "error", "query")}, default=str), flush=True)
    time.sleep(1.0)
    cnn_fs = _ensure_fullscreen("Nougat32_1")
    print("CNN_FS", json.dumps(cnn_fs, default=str), flush=True)

    # Short daytime takes while booth still held — release booth after so desk can continue.
    recs = []
    for iid, label in (("Nougat32", "FOX_NEWS"), ("Nougat32_1", "CNN")):
        rec = start_on_air_record(
            instance_id=iid,
            minutes=20.0,
            channel_id=label,
            detach=True,
            root=root,
        )
        recs.append({"instance_id": iid, "channel_id": label, **{k: rec.get(k) for k in ("ok", "session_id", "pid", "detached", "error")}})
        print("REC", json.dumps(recs[-1], default=str), flush=True)

    out = {
        "fox": {"open": fox, "fullscreen": fox_fs},
        "cnn": {"open": cnn, "fullscreen": cnn_fs},
        "records": recs,
        "engines": list_running_engines(),
    }
    path = root / "work" / "teach_atoms" / "fox_cnn_dual.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print("WROTE", path, flush=True)
    return 0 if all(r.get("ok") for r in recs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
