"""Open US NEWS → FOX NEWS / CNN on dual fleet; start 20m captures."""

from __future__ import annotations

import json
import time

from .config import ensure_data_layout
from .farm_loop import start_on_air_record
from .instances import list_running_engines
from .streamers_nav import load_routes, run_route, save_routes
from .streamers_recover import rematchimize_player, snapshot
from .instances import get_instance


def main() -> int:
    root = ensure_data_layout()
    # Force-refresh default routes so FOX_NEWS_US / CNN_US exist on disk.
    data = load_routes(root)
    defaults = __import__(
        "tools.windows_lab.streamers_nav", fromlist=["_default_routes"]
    )._default_routes()["routes"]
    for rid in ("FOX_NEWS_US", "CNN_US"):
        data.setdefault("routes", {})[rid] = defaults[rid]
    save_routes(data, root)

    print("engines", list_running_engines(), flush=True)

    fox = run_route(
        "FOX_NEWS_US",
        instance_id="Nougat32",
        root=root,
        open_player=True,
        save_as="FOX_NEWS_US",
    )
    print(
        "FOX",
        json.dumps(
            {k: fox.get(k) for k in ("ok", "final_place", "error", "route_id")},
            default=str,
        ),
        flush=True,
    )
    if not fox.get("ok"):
        rematchimize_player(get_instance("Nougat32", root))
    time.sleep(1.0)
    fox_snap = snapshot("Nougat32", take_frame=True)
    print("FOX_kind", fox_snap.get("kind"), "texts", (fox_snap.get("texts") or [])[:12], flush=True)

    cnn = run_route(
        "CNN_US",
        instance_id="Nougat32_1",
        root=root,
        open_player=True,
        save_as="CNN_US",
    )
    print(
        "CNN",
        json.dumps(
            {k: cnn.get(k) for k in ("ok", "final_place", "error", "route_id")},
            default=str,
        ),
        flush=True,
    )
    if not cnn.get("ok"):
        rematchimize_player(get_instance("Nougat32_1", root))
    time.sleep(1.0)
    cnn_snap = snapshot("Nougat32_1", take_frame=True)
    print("CNN_kind", cnn_snap.get("kind"), "texts", (cnn_snap.get("texts") or [])[:12], flush=True)

    recs = []
    for iid, cid in (("Nougat32", "FOX_NEWS_US"), ("Nougat32_1", "CNN_US")):
        rec = start_on_air_record(
            instance_id=iid,
            minutes=20.0,
            channel_id=cid,
            detach=True,
            root=root,
        )
        row = {
            "instance_id": iid,
            "channel_id": cid,
            **{k: rec.get(k) for k in ("ok", "session_id", "pid", "detached", "error")},
        }
        recs.append(row)
        print("REC", json.dumps(row, default=str), flush=True)

    out = {
        "fox": fox,
        "cnn": cnn,
        "fox_kind": fox_snap.get("kind"),
        "cnn_kind": cnn_snap.get("kind"),
        "records": recs,
        "engines": list_running_engines(),
    }
    path = root / "work" / "teach_atoms" / "foxnews_cnn_now.json"
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print("WROTE", path, flush=True)
    return 0 if all(r.get("ok") for r in recs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
