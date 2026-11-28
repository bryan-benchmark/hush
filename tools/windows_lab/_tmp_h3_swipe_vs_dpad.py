"""H3: from STRICT guide only — swipe vs DPAD causes home eject?

Hard gate: if tier != strict at arm start, abort that arm (do not pollute like H2 G1).

Arms:
  S1_swipe — 20 fine grid swipes, dump only start+end (+ focus check each swipe for home)
  S2_dpad  — 20 KEYCODE_DPAD_DOWN (20), same observe policy

Nougat32 only. No Search.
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
N = 20
GRID_DOWN = ("520", "700", "520", "480", "280")
GRID_UP = ("520", "480", "520", "700", "280")
RAIL_DOWN = ("160", "720", "160", "380", "350")
DPAD_DOWN = "20"  # KEYCODE_DPAD_DOWN


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _inst():
    inst = get_instance(IID)
    connect_adb(inst)
    wait_for_adb(inst, seconds=40)
    return inst


def guide_tier(texts: list[str], place: str) -> str:
    low = " | ".join(texts).lower()
    if place == "bluestacks_home" or "popular games" in low or "HOME_VIA_FOCUS" in texts:
        return "home"
    if place == "dump_dead" or "DUMP_FAILED" in texts:
        return "dead"
    has_chrome = "All channels" in texts or "Favorites" in texts
    has_dashed = any(t.strip().startswith("-------") for t in texts)
    has_kids = any(t.startswith("US: ") for t in texts)
    if place in ("section_grid", "guide_rail"):
        if has_chrome or has_dashed:
            return "strict"
        if has_kids:
            return "weak"
    if place == "player":
        return "player"
    return "other"


class Log:
    def __init__(self, root: Path):
        self.dir = (
            root
            / "work"
            / "h3_swipe_vs_dpad"
            / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
        )
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.dir / "EVENTS.jsonl"
        self.n = 0

    def write(self, **row: Any) -> None:
        self.n += 1
        row = {"i": self.n, "utc": _now(), **row}
        with self.jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        flag = " *** HOME ***" if row.get("ejected") or row.get("tier") == "home" else ""
        print(
            f"[{self.n}] {row.get('event')} arm={row.get('arm', '-')} "
            f"{row.get('action', '')} tier={row.get('tier', row.get('tier_after', ''))} "
            f"{row.get('note', '')}{flag}",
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
            ui = dump_ui_soft(inst, probe / "ui.xml", caller="h3_swipe_vs_dpad", tries=1)
            texts = _texts(ui) if ui is not None else []
            place = classify_place(texts).get("place") or "unknown"
            dump_ok = "DUMP_FAILED" not in texts
        adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_h3.png"], timeout=20)
        adb(inst, ["pull", "/sdcard/ohush_h3.png", str(probe / "frame.png")], timeout=20)
        if not dump:
            _rc, focus = adb(inst, ["shell", "dumpsys", "window", "windows"], timeout=15)
            blob = (focus or "").lower()
            if "launcher3" in blob or "bluestacks.launcher" in blob or "homeactivity" in blob:
                place = "bluestacks_home"
                texts = ["HOME_VIA_FOCUS"]
            else:
                place = "no_dump_ok"
        tier = guide_tier(texts, place)
        obs = {
            "place": place,
            "tier": tier,
            "dump_ok": dump_ok,
            "all_texts": texts,
            "texts_head": texts[:20],
            "dashed": [t for t in texts if t.startswith("-------")][:6],
            "us_children": [t for t in texts if t.startswith("US: ")][:12],
            "frame": str(probe / "frame.png"),
            "ui": ui,
        }
        self.write(
            event="observe",
            arm=arm,
            tag=tag,
            tier=tier,
            place=place,
            dump=dump,
            dump_ok=dump_ok,
            dashed=obs["dashed"],
            kids=obs["us_children"][:3],
            frame=obs["frame"],
            note=tag,
        )
        return obs


def solo() -> None:
    if "Nougat32_1" in list_running_engines():
        stop_bluestacks("Nougat32_1", hard=True, wait_sec=60)
        time.sleep(2)
    if "Nougat32" not in list_running_engines():
        launch_bluestacks(get_instance(IID), launch_app=True)
        time.sleep(22)


def leave_home(log: Log, obs: dict, arm: str) -> dict:
    if obs.get("tier") != "home":
        return obs
    launch_bluestacks(_inst(), launch_app=True)
    time.sleep(2.5)
    for _ in range(4):
        adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
        time.sleep(0.85)
    return log.observe("after_relaunch", arm=arm, dump=True)


def land_strict(log: Log, obs: dict, *, tries: int = 20) -> dict:
    """Reach strict or return best effort. Caller must gate."""
    obs = leave_home(log, obs, "setup")
    for i in range(tries):
        if obs.get("tier") == "strict":
            return obs
        if obs.get("tier") == "home":
            obs = leave_home(log, obs, "setup")
            continue
        if obs.get("tier") in ("player", "dead", "other"):
            adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
            time.sleep(0.9)
            obs = log.observe(f"back_{i}", arm="setup", dump=True)
            continue
        texts = obs.get("all_texts") or []
        ui = obs.get("ui")
        if "All channels" in texts and ui is not None:
            _tap_text(_inst(), ui, "All channels", prefer="rail")
            time.sleep(1.0)
            obs = log.observe(f"all_ch_{i}", arm="setup", dump=True)
            continue
        if "US SPORTS" in texts and ui is not None:
            _tap_text(_inst(), ui, "US SPORTS", prefer="rail")
            time.sleep(1.0)
            obs = log.observe(f"sports_{i}", arm="setup", dump=True)
            if obs.get("tier") == "strict":
                return obs
            continue
        adb(_inst(), ["shell", "input", "swipe", *RAIL_DOWN], timeout=10)
        time.sleep(0.5)
        obs = log.observe(f"rail_{i}", arm="setup", dump=True)
    return obs


def run_arm(
    log: Log,
    *,
    arm: str,
    mode: str,
    obs: dict,
) -> tuple[dict, dict]:
    print(f"\n=== {arm} mode={mode} start tier={obs.get('tier')} ===", flush=True)
    if obs.get("tier") != "strict":
        summary = {
            "arm": arm,
            "mode": mode,
            "aborted": True,
            "reason": f"not_strict_start tier={obs.get('tier')}",
            "swipes": 0,
            "home_ejects": 0,
            "end_tier": obs.get("tier"),
        }
        log.write(event="arm_summary", **summary, note="ABORTED_NOT_STRICT")
        print(f"=== {arm} ABORTED not strict ===", flush=True)
        return obs, summary

    homes = 0
    steps = 0
    for i in range(N):
        before = obs.get("tier")
        if mode == "swipe":
            coords = GRID_DOWN if i % 2 == 0 else GRID_UP
            adb(_inst(), ["shell", "input", "swipe", *coords], timeout=10)
            params = {"kind": "grid", "coords": list(coords), "i": i}
            action = "swipe"
        else:
            adb(_inst(), ["shell", "input", "keyevent", DPAD_DOWN], timeout=10)
            params = {"key": int(DPAD_DOWN), "i": i}
            action = "dpad_down"
        time.sleep(0.4)
        steps += 1
        # focus-only mid arm (no uiautomator) — isolate gesture
        obs = log.observe(f"{arm}_{i}", arm=arm, dump=False)
        ejected = obs.get("tier") == "home"
        log.write(
            event="act",
            arm=arm,
            action=action,
            params=params,
            tier_before=before,
            tier_after=obs.get("tier"),
            place_after=obs.get("place"),
            ejected=ejected,
            note=f"step_{i}",
        )
        if ejected:
            homes += 1
            print(f"{arm} HOME on step {i}", flush=True)
            obs = leave_home(log, obs, arm)
            break

    obs = log.observe(f"{arm}_final", arm=arm, dump=True)
    summary = {
        "arm": arm,
        "mode": mode,
        "aborted": False,
        "steps": steps,
        "home_ejects": homes,
        "end_tier": obs.get("tier"),
        "end_place": obs.get("place"),
        "start_was_strict": True,
    }
    log.write(event="arm_summary", **summary)
    print(f"=== {arm} DONE homes={homes} steps={steps} ===", flush=True)
    return obs, summary


def main() -> int:
    root = ensure_data_layout()
    log = Log(root)
    print(f"H3 dir {log.dir}", flush=True)
    print(
        "H3: from STRICT only — swipe vs DPAD home eject.\n"
        f"Budget: {N} steps/arm. Abort arm if not strict at start.",
        flush=True,
    )
    solo()
    log.write(event="engines", running=list_running_engines())

    obs = log.observe("baseline", arm="setup", dump=True)
    obs = land_strict(log, obs)
    if obs.get("tier") != "strict":
        # One hard relaunch cycle then retry
        launch_bluestacks(_inst(), launch_app=True)
        time.sleep(3)
        for _ in range(5):
            adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
            time.sleep(0.8)
        obs = log.observe("setup_retry", arm="setup", dump=True)
        obs = land_strict(log, obs, tries=24)

    obs, s1 = run_arm(log, arm="S1_swipe", mode="swipe", obs=obs)

    obs = leave_home(log, obs, "setup")
    obs = land_strict(log, obs, tries=24)
    obs, s2 = run_arm(log, arm="S2_dpad", mode="dpad", obs=obs)

    s1h = s1.get("home_ejects", 0)
    s2h = s2.get("home_ejects", 0)
    aborted = s1.get("aborted") or s2.get("aborted")

    if aborted and (s1.get("aborted") and s2.get("aborted")):
        result = "INCONCLUSIVE_SETUP"
        interp = "Could not start either arm on strict guide."
    elif s1.get("aborted"):
        result = "INCONCLUSIVE_SETUP"
        interp = f"Swipe arm aborted (not strict). DPAD homes={s2h}."
    elif s2.get("aborted"):
        result = "INCONCLUSIVE_SETUP"
        interp = f"DPAD arm aborted (not strict). Swipe homes={s1h}."
    elif s1h > s2h and s1h >= 1:
        result = "SUPPORTS_H3_SWIPE"
        interp = (
            f"Swipe ejected {s1h}x, DPAD {s2h}x from strict — "
            "input swipe geometry/gesture is the eject driver."
        )
    elif s2h > s1h and s2h >= 1:
        result = "SUPPORTS_H3_DPAD_OR_FOCUS"
        interp = (
            f"DPAD ejected more ({s2h} vs {s1h}) — focus/list nav, not swipe coords."
        )
    elif s1h >= 1 and s2h >= 1:
        result = "REJECTS_H3_BOTH"
        interp = (
            f"Both ejected from strict (swipe {s1h}, dpad {s2h}) — "
            "BlueStacks/session instability, not input modality alone."
        )
    elif s1h == 0 and s2h == 0:
        result = "INCONCLUSIVE_NO_EJECT"
        interp = "Neither ejected from strict in 20 steps — need longer run or dual-instance stress."
    else:
        result = "INCONCLUSIVE"
        interp = "Mixed."

    verdict = {
        "hypothesis": "H3_swipe_vs_dpad_from_strict",
        "utc": _now(),
        "S1_swipe": s1,
        "S2_dpad": s2,
        "engines": list_running_engines(),
        "result": result,
        "interpretation": interp,
        "dir": str(log.dir),
    }
    (log.dir / "VERDICT.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    (log.dir / "VERDICT.md").write_text(
        "\n".join(
            [
                "# H3 swipe vs DPAD verdict",
                "",
                f"- **{result}**",
                f"- {interp}",
                f"- S1 swipe: {s1}",
                f"- S2 dpad: {s2}",
                f"- `{log.dir}`",
                "",
            ]
        ),
        encoding="utf-8",
    )
    with (root / "indexes" / "NAV_MOVE_LOG.md").open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## H3 swipe vs DPAD `{log.dir.name}`\n\n"
            f"- **{result}** — {interp}\n"
            f"- `{log.dir}`\n"
        )
    print("\n=== VERDICT ===", flush=True)
    print(json.dumps(verdict, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
