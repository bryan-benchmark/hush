"""H2: dump/observe between swipes causes BlueStacks home eject.

Arms (Nougat32 only, no Search):
  G1_gesture_only — 20 fine grid swipes, NO uiautomator dump between
  G2_dump_every   — same 20 swipes, soft dump after each

Pre: STRICT guide (All channels or dashed). Nougat32_1 must be off.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.instances import (
    adb,
    connect_adb,
    get_instance,
    launch_bluestacks,
    list_running_engines,
    stop_bluestacks,
    wait_for_adb,
)
from tools.windows_lab.streamers_nav import classify_place
from tools.windows_lab.streamers_open import _tap_text, _texts
from tools.windows_lab.ui_dump import dump_ui_soft

IID = "Nougat32"
N_SWIPES = 20
GRID_DOWN = ("520", "700", "520", "480", "280")
GRID_UP = ("520", "480", "520", "700", "280")
RAIL_DOWN = ("160", "720", "160", "380", "350")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _inst():
    inst = get_instance(IID)
    connect_adb(inst)
    wait_for_adb(inst, seconds=40)
    return inst


def guide_tier(texts: list[str], place: str) -> str:
    low = " | ".join(texts).lower()
    if place == "bluestacks_home" or "popular games" in low:
        return "home"
    if place == "dump_dead" or "DUMP_FAILED" in texts:
        return "dead"
    has_all = "All channels" in texts
    has_fav = "Favorites" in texts
    has_dashed = any(t.strip().startswith("-------") for t in texts)
    has_kids = any(t.startswith("US: ") for t in texts)
    if place in ("section_grid", "guide_rail"):
        if has_all or has_fav or has_dashed:
            return "strict"
        if has_kids:
            return "weak"
    if place == "player":
        return "player"
    return "other"


class Log:
    def __init__(self, root: Path):
        self.dir = root / "work" / "h2_dump_vs_gesture" / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.dir / "EVENTS.jsonl"
        self.n = 0

    def write(self, row: dict) -> None:
        self.n += 1
        row = {"i": self.n, "utc": _now(), **row}
        with self.jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        eject = " *** HOME ***" if row.get("tier") == "home" or row.get("ejected") else ""
        print(
            f"[{self.n}] {row.get('event')} arm={row.get('arm', '-')} "
            f"{row.get('action', '')} tier={row.get('tier', row.get('tier_after', ''))} "
            f"place={row.get('place', row.get('place_after', ''))}{eject} {row.get('note', '')}",
            flush=True,
        )

    def observe(self, tag: str, *, arm: str = "", dump: bool = True) -> dict[str, Any]:
        inst = _inst()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)[:80]
        probe = self.dir / f"{self.n:03d}_{safe}"
        probe.mkdir(parents=True, exist_ok=True)
        texts: list[str] = []
        place = "unknown"
        dump_ok = False
        ui = None
        if dump:
            ui = dump_ui_soft(inst, probe / "ui.xml", caller="h2_dump_vs_gesture", tries=1)
            texts = _texts(ui) if ui is not None else []
            place = classify_place(texts).get("place") or "unknown"
            dump_ok = "DUMP_FAILED" not in texts
        # Always screencap (cheap vs dump) so we can see home without dump on G1 mid-arm
        adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_h2.png"], timeout=20)
        adb(inst, ["pull", "/sdcard/ohush_h2.png", str(probe / "frame.png")], timeout=20)
        # Lightweight home detect without dump: pull fails empty; also shell dumpsys
        if not dump:
            rc, focus = adb(
                inst,
                ["shell", "dumpsys", "window", "windows"],
                timeout=15,
            )
            blob = (focus or "").lower()
            if "launcher3" in blob or "bluestacks.launcher" in blob or "homeactivity" in blob:
                place = "bluestacks_home"
                texts = ["HOME_VIA_FOCUS"]
            else:
                place = place if place != "unknown" else "no_dump"
        tier = guide_tier(texts, place)
        obs = {
            "place": place,
            "tier": tier,
            "dump_ok": dump_ok,
            "texts_head": texts[:20],
            "dashed": [t for t in texts if t.startswith("-------")][:6],
            "us_children": [t for t in texts if t.startswith("US: ")][:12],
            "all_channels": "All channels" in texts,
            "frame": str(probe / "frame.png"),
            "xml": str(probe / "ui.xml") if dump else None,
            "ui": ui,
            "all_texts": texts,
        }
        self.write(
            {
                "event": "observe",
                "arm": arm,
                "tag": tag,
                "tier": tier,
                "place": place,
                "dump": dump,
                "dump_ok": dump_ok,
                "all_channels": obs["all_channels"],
                "dashed": obs["dashed"],
                "kids_head": obs["us_children"][:4],
                "frame": obs["frame"],
            }
        )
        return obs


def ensure_solo_nougat32(log: Log) -> None:
    running = list_running_engines()
    log.write({"event": "engines", "running": running, "note": "precheck"})
    if "Nougat32_1" in running:
        info = stop_bluestacks("Nougat32_1", hard=True, wait_sec=60)
        log.write({"event": "stop_nougat32_1", "info": info})
        time.sleep(2)
    if "Nougat32" not in list_running_engines():
        i = get_instance(IID)
        info = launch_bluestacks(i, launch_app=True)
        log.write({"event": "launch_nougat32", "info": info})
        time.sleep(20)


def leave_home(log: Log, obs: dict, arm: str) -> dict:
    if obs.get("tier") != "home" and obs.get("place") != "bluestacks_home":
        return obs
    before = obs
    launch_bluestacks(_inst(), launch_app=True)
    time.sleep(2.5)
    for _ in range(3):
        adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
        time.sleep(0.8)
    obs = log.observe("after_relaunch", arm=arm, dump=True)
    log.write(
        {
            "event": "act",
            "arm": arm,
            "action": "relaunch",
            "tier_before": before.get("tier"),
            "tier_after": obs.get("tier"),
            "place_after": obs.get("place"),
            "ejected": False,
        }
    )
    return obs


def land_strict(log: Log, obs: dict) -> dict:
    obs = leave_home(log, obs, "setup")
    for i in range(14):
        if obs.get("tier") == "strict":
            return obs
        texts = obs.get("all_texts") or []
        ui = obs.get("ui")
        if "All channels" in texts and ui is not None:
            before = obs
            tap = _tap_text(_inst(), ui, "All channels", prefer="rail")
            time.sleep(1.0)
            obs = log.observe(f"tap_all_{i}", arm="setup", dump=True)
            log.write(
                {
                    "event": "act",
                    "arm": "setup",
                    "action": "tap_all_channels",
                    "xy": (tap or {}).get("xy"),
                    "tier_after": obs.get("tier"),
                    "place_after": obs.get("place"),
                }
            )
            continue
        if "US SPORTS" in texts and ui is not None:
            before = obs
            tap = _tap_text(_inst(), ui, "US SPORTS", prefer="rail")
            time.sleep(1.0)
            obs = log.observe(f"tap_sports_{i}", arm="setup", dump=True)
            log.write(
                {
                    "event": "act",
                    "arm": "setup",
                    "action": "tap_us_sports",
                    "xy": (tap or {}).get("xy"),
                    "tier_after": obs.get("tier"),
                }
            )
            if obs.get("tier") == "strict":
                return obs
        before = obs
        adb(_inst(), ["shell", "input", "swipe", *RAIL_DOWN], timeout=10)
        time.sleep(0.5)
        obs = log.observe(f"rail_{i}", arm="setup", dump=True)
        log.write(
            {
                "event": "act",
                "arm": "setup",
                "action": "rail_down",
                "tier_after": obs.get("tier"),
                "ejected": obs.get("tier") == "home",
            }
        )
        if obs.get("tier") == "home":
            obs = leave_home(log, obs, "setup")
    return obs


def run_arm(log: Log, *, arm: str, dump_each: bool, obs: dict) -> tuple[dict, dict]:
    print(f"\n=== {arm} dump_each={dump_each} start tier={obs.get('tier')} ===", flush=True)
    homes = 0
    swipes = 0
    if obs.get("tier") != "strict":
        log.write({"event": "warn", "arm": arm, "note": f"start tier={obs.get('tier')} wanted strict"})

    for i in range(N_SWIPES):
        coords = GRID_DOWN if i % 2 == 0 else GRID_UP
        kind = "grid_down" if i % 2 == 0 else "grid_up"
        before_tier = obs.get("tier")
        adb(_inst(), ["shell", "input", "swipe", *coords], timeout=10)
        time.sleep(0.45)
        swipes += 1
        if dump_each:
            obs = log.observe(f"{arm}_after_{i}", arm=arm, dump=True)
        else:
            # No dump — focus check only every swipe (cheap) to catch home
            obs = log.observe(f"{arm}_after_{i}", arm=arm, dump=False)
        ejected = obs.get("tier") == "home" or obs.get("place") == "bluestacks_home"
        log.write(
            {
                "event": "act",
                "arm": arm,
                "action": "swipe",
                "params": {"kind": kind, "coords": list(coords), "i": i},
                "tier_before": before_tier,
                "tier_after": obs.get("tier"),
                "place_after": obs.get("place"),
                "dump_each": dump_each,
                "ejected": ejected,
                "note": f"swipe_{i}",
            }
        )
        if ejected:
            homes += 1
            print(f"{arm} HOME on swipe {i}", flush=True)
            obs = leave_home(log, obs, arm)
            # re-land strict once to continue? No — stop arm for clean rate
            break

    # End dump for G1 so we know final state
    if not dump_each:
        obs = log.observe(f"{arm}_final_dump", arm=arm, dump=True)

    summary = {
        "arm": arm,
        "dump_each": dump_each,
        "swipes": swipes,
        "home_ejects": homes,
        "end_tier": obs.get("tier"),
        "end_place": obs.get("place"),
    }
    log.write({"event": "arm_summary", **summary})
    print(f"=== {arm} DONE homes={homes} swipes={swipes} ===", flush=True)
    return obs, summary


def main() -> int:
    root = ensure_data_layout()
    log = Log(root)
    print(f"H2 dir {log.dir}", flush=True)
    print(
        "H2: dump-every-swipe causes home more than gesture-only.\n"
        f"Budget: {N_SWIPES} fine grid swipes per arm. Nougat32 only.",
        flush=True,
    )
    ensure_solo_nougat32(log)

    obs = log.observe("baseline", arm="setup", dump=True)
    obs = land_strict(log, obs)
    if obs.get("tier") != "strict":
        print(f"FAIL setup: could not reach strict (tier={obs.get('tier')})", flush=True)

    obs, g1 = run_arm(log, arm="G1_gesture_only", dump_each=False, obs=obs)

    obs = leave_home(log, obs, "setup")
    obs = land_strict(log, obs)
    obs, g2 = run_arm(log, arm="G2_dump_every", dump_each=True, obs=obs)

    g1h, g2h = g1["home_ejects"], g2["home_ejects"]
    verdict = {
        "hypothesis": "H2_dump_between_swipes_causes_home",
        "utc": _now(),
        "G1_gesture_only": g1,
        "G2_dump_every": g2,
        "engines_final": list_running_engines(),
        "result": None,
        "interpretation": "",
        "dir": str(log.dir),
    }
    if g2h > g1h and g2h >= 1:
        verdict["result"] = "SUPPORTS_H2"
        verdict["interpretation"] = (
            f"Dump-every ejected {g2h}x vs gesture-only {g1h}x — "
            "uiautomator dump/heal between swipes is the eject driver."
        )
    elif g1h >= 1 and g1h >= g2h:
        verdict["result"] = "REJECTS_H2"
        verdict["interpretation"] = (
            f"Gesture-only ejected as much or more ({g1h} vs {g2h}) — "
            "root cause is the swipe/BlueStacks, not dump-between."
        )
    elif g1h == 0 and g2h == 0:
        verdict["result"] = "INCONCLUSIVE_NO_EJECT"
        verdict["interpretation"] = (
            "Neither arm ejected — need longer budget, dual-instance stress, or different gesture."
        )
    else:
        verdict["result"] = "INCONCLUSIVE"
        verdict["interpretation"] = "Mixed precondition / counts."

    (log.dir / "VERDICT.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    (log.dir / "VERDICT.md").write_text(
        "\n".join(
            [
                "# H2 dump vs gesture verdict",
                "",
                f"- **{verdict['result']}**",
                f"- {verdict['interpretation']}",
                f"- G1 gesture-only: homes={g1h}/{g1['swipes']}",
                f"- G2 dump-every: homes={g2h}/{g2['swipes']}",
                f"- `{log.dir}`",
                "",
            ]
        ),
        encoding="utf-8",
    )
    pointer = root / "indexes" / "NAV_MOVE_LOG.md"
    with pointer.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## H2 dump vs gesture `{log.dir.name}`\n\n"
            f"- **{verdict['result']}** — {verdict['interpretation']}\n"
            f"- G1={g1h}/{g1['swipes']} · G2={g2h}/{g2['swipes']}\n"
            f"- `{log.dir}`\n"
        )
    print("\n=== VERDICT ===", flush=True)
    print(json.dumps(verdict, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
