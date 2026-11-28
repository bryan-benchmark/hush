"""Watch-only: dump both Streamers while owner opens ESPN / ESPN2.

No taps, no Back, no swipes — observe only. Booth should be held.
Writes work/owner_open_watch/run_*/ with xml + png + EVENTS.jsonl + SUMMARY.md
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.instances import adb, connect_adb, get_instance, wait_for_adb
from tools.windows_lab.streamers_nav import classify_place
from tools.windows_lab.streamers_open import _texts
from tools.windows_lab.ui_dump import dump_ui_soft

INSTANCES = ("Nougat32", "Nougat32_1")
POLL_S = 2.5
MAX_MIN = 12


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def observe(inst: dict, probe: Path, tag: str) -> dict:
    probe.mkdir(parents=True, exist_ok=True)
    ui = dump_ui_soft(inst, probe / f"{tag}.xml", caller="owner_watch", tries=2)
    texts = _texts(ui) if ui is not None else []
    place = (classify_place(texts).get("place") if texts else "dump_dead") or "unknown"
    try:
        adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_own.png"], timeout=15)
        adb(inst, ["pull", "/sdcard/ohush_own.png", str(probe / f"{tag}.png")], timeout=15)
    except Exception:
        pass
    us_kids = [t for t in texts if t.startswith("US: ")][:12]
    parents = [
        t
        for t in texts
        if t
        in (
            "US SPORTS",
            "US NEWS",
            "US ENTERTAINMENT",
            "All channels",
            "Favorites",
            "HOLIDAY SECTION",
            "NFL A",
            "NFL T",
        )
    ]
    return {
        "utc": _now(),
        "place": place,
        "texts_head": texts[:24],
        "us_children": us_kids,
        "parents_visible": parents,
        "has_espn": any(t in ("US: ESPN", "US: ESPN 2", "US: ESPN2") for t in texts),
        "playerish": place in {"player", "player_fullscreen", "player_or_blank"},
        "dump_ok": "DUMP_FAILED" not in texts and place != "dump_dead",
    }


def main() -> int:
    root = ensure_data_layout()
    run = root / "work" / "owner_open_watch" / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
    run.mkdir(parents=True, exist_ok=True)
    events: list[dict] = []
    last: dict[str, str] = {}
    print(json.dumps({"watching": True, "dir": str(run), "poll_s": POLL_S}), flush=True)
    print("OWNER: open Player0 → ESPN, Player1 → ESPN2. Watching dumps only.", flush=True)

    insts = {}
    for iid in INSTANCES:
        insts[iid] = get_instance(iid, root)
        connect_adb(insts[iid])
        wait_for_adb(insts[iid], 40)

    deadline = time.time() + MAX_MIN * 60
    n = 0
    while time.time() < deadline:
        n += 1
        row = {"n": n, "utc": _now(), "instances": {}}
        both_player = True
        for iid in INSTANCES:
            obs = observe(insts[iid], run / iid / f"{n:03d}", f"{n:03d}")
            row["instances"][iid] = {
                k: obs[k]
                for k in (
                    "place",
                    "parents_visible",
                    "us_children",
                    "has_espn",
                    "playerish",
                    "dump_ok",
                    "texts_head",
                )
            }
            sig = f"{obs['place']}|{obs.get('us_children')}|{obs.get('parents_visible')}|{obs['playerish']}"
            if last.get(iid) != sig:
                events.append(
                    {
                        "utc": _now(),
                        "instance_id": iid,
                        "n": n,
                        "place": obs["place"],
                        "parents_visible": obs["parents_visible"],
                        "us_children": obs["us_children"],
                        "has_espn": obs["has_espn"],
                        "playerish": obs["playerish"],
                        "texts_head": obs["texts_head"][:16],
                    }
                )
                print(
                    f"[{iid}] #{n} {obs['place']} parents={obs['parents_visible'][:6]} "
                    f"kids={obs['us_children'][:6]} player={obs['playerish']}",
                    flush=True,
                )
                last[iid] = sig
            if not (obs["playerish"] or obs["has_espn"]):
                both_player = False
        # success: both look like player / ESPN on air
        p0 = row["instances"]["Nougat32"]
        p1 = row["instances"]["Nougat32_1"]
        if (p0["playerish"] or p0["has_espn"]) and (p1["playerish"] or p1["has_espn"]):
            # need a couple stable polls
            if n >= 2 and p0["playerish"] and p1["playerish"]:
                print("BOTH_PLAYER", flush=True)
                events.append({"utc": _now(), "op": "both_player", "n": n})
                break
        time.sleep(POLL_S)

    (run / "EVENTS.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )
    md = [
        "# Owner open watch",
        "",
        f"Dir `{run}`",
        f"Events: {len(events)}",
        "",
    ]
    for e in events:
        if e.get("op"):
            md.append(f"- **{e['op']}** n={e.get('n')}")
        else:
            md.append(
                f"- `{e.get('instance_id')}` #{e.get('n')} **{e.get('place')}** "
                f"parents={e.get('parents_visible')} kids={e.get('us_children')}"
            )
    (run / "SUMMARY.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    # pointer
    pointer = root / "indexes" / "NAV_MOVE_LOG.md"
    with pointer.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## Owner open watch `{run.name}`\n\n"
            f"- Events {len(events)}\n"
            f"- `{run}`\n"
        )
    print(json.dumps({"done": True, "dir": str(run), "events": len(events)}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
