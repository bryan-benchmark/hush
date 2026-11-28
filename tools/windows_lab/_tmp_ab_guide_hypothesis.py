"""A/B test: false on_guide (weak chrome) vs home eject.

Hypothesis H1: Acting while WEAK guide (US: children, no All channels /
Favorites / dashed) causes BlueStacks home ejects more than STRICT guide
(All channels or Favorites or dashed present).

Arms (same budget, no Search):
  A_strict — 10 fine grid swipes + 2 Backs while STRICT
  B_weak   — same while WEAK

Also logs H2 probe: soft dumps with heal (observe path) vs note dump_dead.

Booth required. Instance Nougat32 only.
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
    wait_for_adb,
)
from tools.windows_lab.streamers_nav import classify_place
from tools.windows_lab.streamers_open import _tap_text, _texts
from tools.windows_lab.ui_dump import dump_ui_soft

IID = "Nougat32"
SWIPES_PER_ARM = 10
BACKS_PER_ARM = 2
# Fine steps proven safer than long flings (still testing eject, not hunting).
GRID_DOWN = ("520", "700", "520", "480", "280")
GRID_UP = ("520", "480", "520", "700", "280")
RAIL_DOWN = ("160", "720", "160", "380", "350")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _inst():
    inst = get_instance(IID)
    connect_adb(inst)
    wait_for_adb(inst, seconds=25)
    return inst


def guide_tier(obs: dict) -> str:
    """strict | weak | player | home | dead | other"""
    place = obs.get("place")
    texts = obs.get("all_texts") or []
    low = " | ".join(texts).lower()
    if place == "bluestacks_home" or "popular games" in low:
        return "home"
    if place == "dump_dead" or "DUMP_FAILED" in texts:
        return "dead"
    if place == "player" or (
        ("channels list" in low or "multiview" in low)
        and ("stereo" in low or "0 ms" in low)
        and "all channels" not in low
    ):
        return "player"
    has_all = "All channels" in texts
    has_fav = "Favorites" in texts
    has_dashed = bool(obs.get("dashed"))
    has_kids = bool(obs.get("us_children"))
    if place in ("section_grid", "guide_rail"):
        if has_all or has_fav or has_dashed:
            return "strict"
        if has_kids:
            return "weak"
    return "other"


class AbLog:
    def __init__(self, root: Path):
        self.root = root
        self.dir = root / "work" / "ab_guide_hypothesis" / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.dir / "EVENTS.jsonl"
        self.n = 0
        self.home_events: list[dict] = []

    def observe(self, tag: str, *, arm: str = "", note: str = "") -> dict[str, Any]:
        inst = _inst()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)[:80]
        probe = self.dir / f"{self.n:03d}_{safe}"
        probe.mkdir(parents=True, exist_ok=True)
        # dump first then frame (match classify to pixels)
        # tries=1 — fail fast; heal/recover thrash is itself a confounder for H1.
        ui = dump_ui_soft(inst, probe / "ui.xml", caller="ab_guide_hypothesis", tries=1)
        texts = _texts(ui) if ui is not None else []
        place = classify_place(texts)
        adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_ab.png"], timeout=20)
        adb(inst, ["pull", "/sdcard/ohush_ab.png", str(probe / "frame.png")], timeout=20)
        dashed = [t for t in texts if t.strip().startswith("-------")]
        us = [t for t in texts if t.startswith("US: ")]
        parents = [
            t
            for t in texts
            if t
            in (
                "US SPORTS",
                "US NEWS",
                "US ENTERTAINMENT",
                "US DOCUMENTARY",
                "US MOVIES",
                "All channels",
                "Favorites",
                "HOLIDAY SECTION",
                "NFL A",
                "NFL Y",
                "NFL T",
            )
        ]
        obs = {
            "place": place.get("place"),
            "evidence": place.get("evidence"),
            "parents_visible": parents,
            "dashed": dashed[:8],
            "us_children": us[:20],
            "texts_head": texts[:40],
            "all_texts": texts,
            "ui": ui,
            "frame": str(probe / "frame.png"),
            "xml": str(probe / "ui.xml"),
            "probe": str(probe),
            "dump_ok": "DUMP_FAILED" not in texts,
        }
        obs["tier"] = guide_tier(obs)
        self.n += 1
        row = {
            "i": self.n,
            "utc": _now(),
            "event": "observe",
            "tag": tag,
            "arm": arm,
            "note": note,
            "tier": obs["tier"],
            "place": obs["place"],
            "dump_ok": obs["dump_ok"],
            "parents": parents,
            "dashed": obs["dashed"],
            "us_children_head": us[:8],
            "texts_head": obs["texts_head"][:12],
            "frame": obs["frame"],
            "xml": obs["xml"],
        }
        self._write(row)
        print(
            f"[{self.n}] OBSERVE arm={arm or '-'} tier={obs['tier']} place={obs['place']} "
            f"dump_ok={obs['dump_ok']} parents={parents[:6]} dashed={obs['dashed'][:2]} "
            f"kids={us[:3]} {note}",
            flush=True,
        )
        if obs["tier"] == "home":
            self.home_events.append(row)
        return obs

    def act(
        self,
        *,
        arm: str,
        action: str,
        params: dict,
        before: dict,
        after: dict,
        note: str = "",
    ) -> None:
        self.n += 1
        ejected = after.get("tier") == "home" or after.get("place") == "bluestacks_home"
        row = {
            "i": self.n,
            "utc": _now(),
            "event": "act",
            "arm": arm,
            "action": action,
            "params": params,
            "note": note,
            "tier_before": before.get("tier"),
            "tier_after": after.get("tier"),
            "place_before": before.get("place"),
            "place_after": after.get("place"),
            "dump_ok_before": before.get("dump_ok"),
            "dump_ok_after": after.get("dump_ok"),
            "ejected_home": ejected,
            "parents_before": before.get("parents_visible"),
            "parents_after": after.get("parents_visible"),
            "dashed_before": before.get("dashed"),
            "dashed_after": after.get("dashed"),
            "kids_before": (before.get("us_children") or [])[:6],
            "kids_after": (after.get("us_children") or [])[:6],
            "frame_before": before.get("frame"),
            "frame_after": after.get("frame"),
        }
        self._write(row)
        flag = " *** HOME_EJECT ***" if ejected else ""
        print(
            f"[{self.n}] ACT arm={arm} {action} {params} :: "
            f"{before.get('tier')}→{after.get('tier')} "
            f"({before.get('place')}→{after.get('place')}){flag} {note}",
            flush=True,
        )
        if ejected:
            self.home_events.append(row)

    def _write(self, row: dict) -> None:
        with self.jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")


def leave_to_streamers(log: AbLog, obs: dict, *, arm: str) -> dict:
    """Get back to Streamers guide chrome. No Search. Limit thrash."""
    dead_streak = 0
    for attempt in range(8):
        if obs.get("tier") in ("strict", "weak"):
            return obs
        if obs.get("tier") == "home" or obs.get("place") == "bluestacks_home" or dead_streak >= 2:
            before = obs
            launch_bluestacks(_inst(), launch_app=True)
            time.sleep(2.5)
            obs = log.observe("relaunch", arm=arm, note=f"am-start attempt={attempt} dead_streak={dead_streak}")
            log.act(
                arm=arm,
                action="relaunch",
                params={"attempt": attempt, "dead_streak": dead_streak},
                before=before,
                after=obs,
            )
            dead_streak = 0 if obs.get("dump_ok") else dead_streak + 1
            continue
        if obs.get("tier") == "dead" or not obs.get("dump_ok"):
            dead_streak += 1
            # Do not Back on dead dumps — that thrashed the hung run. Relaunch path above.
            if dead_streak >= 2:
                continue
            before = obs
            time.sleep(1.2)
            obs = log.observe("wait_dead", arm=arm, note="brief wait before relaunch")
            log.act(arm=arm, action="wait", params={"s": 1.2}, before=before, after=obs)
            continue
        if obs.get("tier") in ("player", "other") or obs.get("place") in (
            "player",
            "player_or_blank",
            "unknown",
        ):
            before = obs
            adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
            time.sleep(0.9)
            obs = log.observe("back_recover", arm=arm)
            log.act(arm=arm, action="back", params={"why": "recover"}, before=before, after=obs)
            continue
        break
    return obs

def open_us_sports_strict(log: AbLog, obs: dict) -> dict:
    """Try to land STRICT: All channels / dashed US SPORTS."""
    obs = leave_to_streamers(log, obs, arm="setup")
    # Scroll rail / tap All channels / US SPORTS
    for i in range(12):
        texts = obs.get("all_texts") or []
        if "All channels" in texts:
            before = obs
            tap = _tap_text(_inst(), before["ui"], "All channels", prefer="rail") if before.get("ui") is not None else None
            time.sleep(1.0)
            obs = log.observe("tap_all_channels", arm="setup")
            log.act(
                arm="setup",
                action="tap",
                params={"label": "All channels", "xy": (tap or {}).get("xy"), "bounds": (tap or {}).get("bounds")},
                before=before,
                after=obs,
            )
        if "US SPORTS" in texts and obs.get("tier") != "strict":
            before = obs
            tap = _tap_text(_inst(), before["ui"], "US SPORTS", prefer="rail") if before.get("ui") is not None else None
            time.sleep(1.0)
            obs = log.observe("tap_us_sports", arm="setup")
            log.act(
                arm="setup",
                action="tap",
                params={"label": "US SPORTS", "xy": (tap or {}).get("xy"), "bounds": (tap or {}).get("bounds")},
                before=before,
                after=obs,
            )
        if obs.get("tier") == "strict":
            return obs
        before = obs
        adb(_inst(), ["shell", "input", "swipe", *RAIL_DOWN], timeout=10)
        time.sleep(0.55)
        obs = log.observe(f"rail_down_setup_{i}", arm="setup")
        log.act(
            arm="setup",
            action="swipe",
            params={"kind": "rail_down", "coords": list(RAIL_DOWN)},
            before=before,
            after=obs,
        )
        if obs.get("tier") == "home":
            obs = leave_to_streamers(log, obs, arm="setup")
    return obs


def make_weak(log: AbLog, obs: dict) -> dict:
    """From strict (or any), scroll channel list until WEAK: kids, no all/fav/dashed."""
    for i in range(16):
        if obs.get("tier") == "weak":
            return obs
        if obs.get("tier") == "home":
            obs = leave_to_streamers(log, obs, arm="setup_weak")
        before = obs
        adb(_inst(), ["shell", "input", "swipe", *GRID_DOWN], timeout=10)
        time.sleep(0.55)
        obs = log.observe(f"grid_down_make_weak_{i}", arm="setup_weak")
        log.act(
            arm="setup_weak",
            action="swipe",
            params={"kind": "grid_down", "coords": list(GRID_DOWN)},
            before=before,
            after=obs,
        )
    return obs


def run_arm(log: AbLog, *, arm: str, obs: dict) -> dict:
    """10 grid swipes (alternating) + 2 Backs. Abort arm early on home (count it)."""
    homes = 0
    actions = 0
    print(f"\n=== ARM {arm} start tier={obs.get('tier')} ===", flush=True)
    if arm == "A_strict" and obs.get("tier") != "strict":
        log.observe("arm_precondition_fail", arm=arm, note=f"wanted strict got {obs.get('tier')}")
    if arm == "B_weak" and obs.get("tier") != "weak":
        log.observe("arm_precondition_fail", arm=arm, note=f"wanted weak got {obs.get('tier')}")

    for i in range(SWIPES_PER_ARM):
        if obs.get("tier") == "home":
            homes += 1
            break
        coords = GRID_DOWN if i % 2 == 0 else GRID_UP
        kind = "grid_down" if i % 2 == 0 else "grid_up"
        before = obs
        adb(_inst(), ["shell", "input", "swipe", *coords], timeout=10)
        time.sleep(0.55)
        obs = log.observe(f"{arm}_{kind}_{i}", arm=arm)
        log.act(
            arm=arm,
            action="swipe",
            params={"kind": kind, "coords": list(coords), "i": i},
            before=before,
            after=obs,
            note=f"budget_swipe_{i}",
        )
        actions += 1
        if obs.get("tier") == "home" or obs.get("place") == "bluestacks_home":
            homes += 1
            print(f"ARM {arm} ejected on swipe {i}", flush=True)
            obs = leave_to_streamers(log, obs, arm=arm)
            break

    for j in range(BACKS_PER_ARM):
        if obs.get("tier") == "home":
            break
        before = obs
        adb(_inst(), ["shell", "input", "keyevent", "4"], timeout=10)
        time.sleep(0.9)
        obs = log.observe(f"{arm}_back_{j}", arm=arm)
        log.act(
            arm=arm,
            action="back",
            params={"j": j},
            before=before,
            after=obs,
            note=f"budget_back_{j}",
        )
        actions += 1
        if obs.get("tier") == "home" or obs.get("place") == "bluestacks_home":
            homes += 1
            print(f"ARM {arm} ejected on back {j}", flush=True)
            obs = leave_to_streamers(log, obs, arm=arm)
            break

    summary = {
        "arm": arm,
        "start_tier_logged": arm,
        "actions": actions,
        "home_ejects": homes,
        "end_tier": obs.get("tier"),
        "end_place": obs.get("place"),
    }
    log._write({"i": log.n + 1, "utc": _now(), "event": "arm_summary", **summary})
    log.n += 1
    print(f"=== ARM {arm} DONE homes={homes} actions={actions} end={obs.get('tier')} ===", flush=True)
    return obs, summary


def main() -> int:
    root = ensure_data_layout()
    log = AbLog(root)
    print(f"AB dir {log.dir}", flush=True)
    print(
        "H1: weak guide actions eject to home more than strict guide actions.\n"
        f"Budget: {SWIPES_PER_ARM} swipes + {BACKS_PER_ARM} backs per arm. No Search.",
        flush=True,
    )

    obs = log.observe("baseline")
    obs = leave_to_streamers(log, obs, arm="setup")
    obs = open_us_sports_strict(log, obs)

    # --- Arm A: STRICT ---
    if obs.get("tier") != "strict":
        # one more observe after forced rail
        obs = open_us_sports_strict(log, obs)
    obs_a = obs
    if obs_a.get("tier") != "strict":
        print(f"WARN: Arm A starting at tier={obs_a.get('tier')} (wanted strict)", flush=True)
    obs, sum_a = run_arm(log, arm="A_strict", obs=obs_a)

    # Re-establish then make WEAK
    obs = leave_to_streamers(log, obs, arm="setup")
    obs = open_us_sports_strict(log, obs)
    obs = make_weak(log, obs)
    if obs.get("tier") != "weak":
        print(f"WARN: Arm B starting at tier={obs.get('tier')} (wanted weak)", flush=True)
    obs, sum_b = run_arm(log, arm="B_weak", obs=obs)

    # Verdict
    a_h, b_h = sum_a["home_ejects"], sum_b["home_ejects"]
    a_n, b_n = max(sum_a["actions"], 1), max(sum_b["actions"], 1)
    verdict = {
        "hypothesis": "H1_false_on_guide_causes_home_eject",
        "utc": _now(),
        "A_strict": sum_a,
        "B_weak": sum_b,
        "home_events_n": len(log.home_events),
        "rate_A": a_h / a_n,
        "rate_B": b_h / b_n,
        "result": None,
        "interpretation": "",
        "dir": str(log.dir),
    }
    if sum_a.get("end_tier") and obs_a.get("tier") != "strict" and sum_a["actions"] == 0:
        verdict["result"] = "INCONCLUSIVE"
        verdict["interpretation"] = "Could not establish STRICT arm precondition."
    elif b_h > a_h and b_h >= 1:
        verdict["result"] = "SUPPORTS_H1"
        verdict["interpretation"] = (
            f"Weak ejected {b_h}x vs strict {a_h}x under same budget — "
            "false on_guide / weak chrome likely drives home eject."
        )
    elif a_h == 0 and b_h == 0:
        verdict["result"] = "REJECTS_H1_OR_UNDERPOWERED"
        verdict["interpretation"] = (
            "No home ejects in either arm — H1 not shown; ejects may need thrash/"
            "dump_dead/heal (H2) or longer budget."
        )
    elif a_h >= b_h and a_h >= 1:
        verdict["result"] = "REJECTS_H1"
        verdict["interpretation"] = (
            f"Strict ejected as much or more ({a_h} vs {b_h}) — root cause is not "
            "weak-vs-strict chrome alone."
        )
    else:
        verdict["result"] = "INCONCLUSIVE"
        verdict["interpretation"] = "Mixed / precondition issues."

    (log.dir / "VERDICT.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    md = [
        "# A/B guide hypothesis verdict",
        "",
        f"- Result: **{verdict['result']}**",
        f"- {verdict['interpretation']}",
        f"- A_strict: homes={a_h} actions={sum_a['actions']} rate={verdict['rate_A']:.1%}",
        f"- B_weak: homes={b_h} actions={sum_b['actions']} rate={verdict['rate_B']:.1%}",
        f"- Events: `{log.jsonl}`",
        "",
    ]
    (log.dir / "VERDICT.md").write_text("\n".join(md), encoding="utf-8")
    # pointer
    pointer = root / "indexes" / "NAV_MOVE_LOG.md"
    with pointer.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## A/B guide hypothesis `{log.dir.name}`\n\n"
            f"- **{verdict['result']}** — {verdict['interpretation']}\n"
            f"- A homes={a_h}/{sum_a['actions']} · B homes={b_h}/{sum_b['actions']}\n"
            f"- `{log.dir}`\n"
        )
    print("\n=== VERDICT ===", flush=True)
    print(json.dumps(verdict, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
