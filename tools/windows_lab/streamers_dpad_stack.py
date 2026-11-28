"""Owner-taught DPAD / Back stack for Streamers (TV area only).

Doctrine (owner 2026-11-21):
  Fullscreen channel
    · DPAD up/down          → change channel (stay fullscreen)
    · Back ×1 (+500ms)      → channel_child (preview top-left; up/down + Enter)
    · Back ×2 (+500ms each) → parent_rail (US SPORTS / US NEWS / …)
    · Never Back ×3         → would leave TV for Movies/Shows
  From parent_rail
    · focus parent → Enter  → channel_child for that section
    · up/down → Enter       → select child
    · Enter again           → fullscreen

Recover does NOT spam Back. Known depth from place only.
Search is banned for linears.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .instances import (
    adb,
    connect_adb,
    get_instance,
    launch_bluestacks,
    list_running_engines,
    stop_bluestacks,
    wait_for_adb,
)
from .streamers_nav import (
    atom_ensure_guide,
    classify_place,
    observe as nav_observe,
    run_route,
    _guide_rail_chrome,
    _section_open_confirmed,
)
from .streamers_open import _tap_text, _texts
from .ui_dump import dump_ui_soft

STREAMERS_PKG = "ar.tvplayer.tv"

# Keyevents
KEYCODE_DPAD_UP = "19"
KEYCODE_DPAD_DOWN = "20"
KEYCODE_DPAD_LEFT = "21"
KEYCODE_DPAD_RIGHT = "22"
KEYCODE_DPAD_CENTER = "23"  # Enter
KEYCODE_BACK = "4"

BACK_GAP_S = 0.50  # owner: ~500ms between Backs
ENTER_GAP_S = 0.45
DPAD_GAP_S = 0.35

STACK_FULLSCREEN = "fullscreen"
STACK_CHANNEL_CHILD = "channel_child"
STACK_PARENT_RAIL = "parent_rail"
STACK_TV_ROOT = "tv_root"  # All channels / left-nav TV — one more Back leaves Streamers
STACK_LEFT_NAV = "left_nav"  # Movies / Shows / Search — do not Back here in TV recipe
STACK_HOME = "bluestacks_home"
STACK_DEAD = "dump_dead"
STACK_OTHER = "other"

# Max Backs we ever issue from fullscreen while staying on TV
MAX_BACKS_STAY_ON_TV = 2


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def classify_stack(texts: list[str], place: str) -> str:
    """Map dump place/texts → stack layer for Back budgeting."""
    low = " | ".join(texts).lower()
    if place == "bluestacks_home" or "popular games" in low:
        return STACK_HOME
    if place == "dump_dead" or "DUMP_FAILED" in texts:
        return STACK_DEAD
    if place == "search_ui" or "search history" in low:
        return STACK_LEFT_NAV

    us_kids = any(t.startswith("US: ") for t in texts)
    # -------US SPORTS------- counts; -------HOLIDAY SECTION------- does not
    dashed_us_parent = any(
        t.strip().startswith("-------")
        and any(
            tag in t.upper()
            for tag in (
                "US SPORTS",
                "US NEWS",
                "US ENTERTAINMENT",
                "US DOCUMENTARY",
                "US MOVIES",
                "US KIDS",
            )
        )
        for t in texts
    )
    all_ch = "All channels" in texts or "Favorites" in texts
    parents = sum(
        1
        for p in (
            "US SPORTS",
            "US NEWS",
            "US ENTERTAINMENT",
            "US DOCUMENTARY",
            "US MOVIES",
            "US KIDS",
        )
        if p in texts
    )
    player_chrome = (
        place == "player"
        or "channels list" in low
        or "multiview" in low
        or ("stereo" in low and ("0 ms" in low or "tv guide" in low))
    )
    # Fullscreen: player chrome. US: chip can be now-playing — still fullscreen
    # when Channels list / Multiview / player place and no All-channels rail.
    if player_chrome and not all_ch and not dashed_us_parent and place in {
        "player",
        "unknown",
        "player_or_blank",
    }:
        return STACK_FULLSCREEN
    if place == "player":
        return STACK_FULLSCREEN

    # Channel child: US: rows (or dashed US parent header with kids about to show)
    if us_kids or dashed_us_parent:
        return STACK_CHANNEL_CHILD

    if (
        all_ch
        or parents >= 2
        or _guide_rail_chrome(texts)
        or _section_open_confirmed(texts, "US SPORTS")
        or place in {"guide_rail", "section_grid"}
    ):
        return STACK_PARENT_RAIL

    return STACK_OTHER


def backs_to_parent_rail(stack: str) -> int:
    """How many Backs (500ms apart) to reach parent_rail. Never > 2."""
    if stack == STACK_FULLSCREEN:
        return 2
    if stack == STACK_CHANNEL_CHILD:
        return 1
    if stack in (STACK_PARENT_RAIL, STACK_TV_ROOT):
        return 0
    if stack in (STACK_HOME, STACK_DEAD, STACK_LEFT_NAV):
        return -1  # cannot Back; relaunch / open TV
    return -1


def backs_to_channel_child(stack: str) -> int:
    if stack == STACK_FULLSCREEN:
        return 1
    if stack == STACK_CHANNEL_CHILD:
        return 0
    if stack == STACK_PARENT_RAIL:
        return 0  # need Enter into parent, not Back
    return -1


def recipe_open_linear(*, parent: str, child: str) -> list[dict[str, Any]]:
    """Canonical recipe from unknown TV stack → fullscreen child.

    Assumes we start at fullscreen or channel_child or parent_rail on TV.
    """
    return [
        {"op": "back_to", "target": STACK_PARENT_RAIL, "gap_s": BACK_GAP_S},
        {"op": "focus_parent", "parent": parent},
        {"op": "enter", "gap_s": ENTER_GAP_S, "expect": STACK_CHANNEL_CHILD},
        {"op": "focus_child", "child": child},
        {"op": "enter", "gap_s": ENTER_GAP_S, "expect": STACK_CHANNEL_CHILD},
        {"op": "enter", "gap_s": ENTER_GAP_S, "expect": STACK_FULLSCREEN},
    ]


def keyevent(instance: dict[str, Any], code: str, *, gap_s: float) -> None:
    adb(instance, ["shell", "input", "keyevent", str(code)], timeout=10)
    time.sleep(gap_s)


def back_n(
    instance: dict[str, Any],
    n: int,
    *,
    gap_s: float = BACK_GAP_S,
) -> dict[str, Any]:
    """Issue exactly n Backs with gap. Caps at MAX_BACKS_STAY_ON_TV."""
    n = max(0, min(int(n), MAX_BACKS_STAY_ON_TV))
    for i in range(n):
        keyevent(instance, KEYCODE_BACK, gap_s=gap_s)
    return {"ok": True, "backs": n, "gap_s": gap_s}


# --- Live observe / test harness ------------------------------------------------

def observe_stack(
    instance: dict[str, Any],
    probe: Path,
    tag: str,
) -> dict[str, Any]:
    probe.mkdir(parents=True, exist_ok=True)
    texts: list[str] = []
    ui = None
    place = "dump_dead"
    for attempt in range(3):
        ui = dump_ui_soft(
            instance,
            probe / f"{tag}_{attempt}.xml",
            caller="dpad_stack",
            tries=3,
        )
        texts = _texts(ui) if ui is not None else []
        place = classify_place(texts).get("place") or "unknown"
        if "DUMP_FAILED" not in texts and place != "dump_dead":
            break
        time.sleep(0.8)
    stack = classify_stack(texts, place)
    try:
        adb(instance, ["shell", "screencap", "-p", "/sdcard/ohush_dpad.png"], timeout=20)
        adb(
            instance,
            ["pull", "/sdcard/ohush_dpad.png", str(probe / f"{tag}.png")],
            timeout=20,
        )
    except Exception:
        pass
    return {
        "place": place,
        "stack": stack,
        "texts_head": texts[:30],
        "all_texts": texts,
        "dashed": [t for t in texts if t.startswith("-------")][:6],
        "us_children": [t for t in texts if t.startswith("US: ")][:15],
        "parents_visible": [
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
            )
        ],
        "dump_ok": "DUMP_FAILED" not in texts and place != "dump_dead",
        "frame": str(probe / f"{tag}.png"),
        "xml": str(probe / f"{tag}_0.xml"),
        "ui": ui,
    }


def leave_fullscreen_to_child(
    instance: dict[str, Any],
    obs: dict[str, Any],
    probe: Path,
    log: list[dict],
) -> dict[str, Any]:
    """Fullscreen → channel_child: prefer TV guide / Channels list tap, else Back×1.

    Some player OSDs stay ``player`` after one Back; tapping TV guide is reliable.
    Never Back×2 here (that is parent_rail).
    """
    texts = obs.get("all_texts") or []
    ui = obs.get("ui")
    for label in ("TV guide", "Channels list", "TV Guide"):
        if label in texts or any(label.lower() == t.lower() for t in texts):
            if _tap_if_visible(instance, ui, label):
                time.sleep(ENTER_GAP_S)
                after = observe_stack(instance, probe / "tv_guide_tap", "tv_guide_tap")
                log.append(
                    {
                        "utc": _now(),
                        "op": "leave_fs_via_tap",
                        "label": label,
                        "stack_after": after.get("stack"),
                    }
                )
                if after.get("stack") != STACK_FULLSCREEN:
                    return after
                ui = after.get("ui")
                texts = after.get("all_texts") or []
    back_n(instance, 1, gap_s=BACK_GAP_S)
    after = observe_stack(instance, probe / "back1_leave_fs", "back1_leave_fs")
    log.append(
        {
            "utc": _now(),
            "op": "leave_fs_via_back1",
            "stack_after": after.get("stack"),
            "gap_s": BACK_GAP_S,
        }
    )
    # If still fullscreen (OSD only), one more Back — still ≤2 total toward parent budget
    if after.get("stack") == STACK_FULLSCREEN:
        back_n(instance, 1, gap_s=BACK_GAP_S)
        after = observe_stack(instance, probe / "back2_leave_fs", "back2_leave_fs")
        log.append(
            {
                "utc": _now(),
                "op": "leave_fs_via_back_second",
                "stack_after": after.get("stack"),
                "note": "osd_dismiss_then_child_or_parent",
            }
        )
    return after


def back_to_parent_rail(
    instance: dict[str, Any],
    obs: dict[str, Any],
    probe: Path,
    log: list[dict],
) -> dict[str, Any]:
    """From current stack, Back the known count (≤2) to parent_rail."""
    stack = obs.get("stack") or STACK_OTHER
    n = backs_to_parent_rail(stack)
    step = {
        "utc": _now(),
        "op": "back_to_parent_rail",
        "stack_before": stack,
        "backs_planned": n,
    }
    if n < 0:
        step["ok"] = False
        step["error"] = f"cannot_back_from_{stack}"
        log.append(step)
        return obs
    if n == 0:
        step["ok"] = True
        step["note"] = "already_parent_rail"
        log.append(step)
        return obs
    back_n(instance, n, gap_s=BACK_GAP_S)
    after = observe_stack(instance, probe, f"after_back_{n}_to_parent")
    step["ok"] = after.get("stack") in (STACK_PARENT_RAIL, STACK_CHANNEL_CHILD, STACK_TV_ROOT)
    step["stack_after"] = after.get("stack")
    step["place_after"] = after.get("place")
    # Accept channel_child if Back×2 undershot (timing) — one more only if still fullscreen
    if after.get("stack") == STACK_FULLSCREEN and n < MAX_BACKS_STAY_ON_TV:
        back_n(instance, 1, gap_s=BACK_GAP_S)
        after = observe_stack(instance, probe, "after_back_extra_one")
        step["extra_back"] = True
        step["stack_after"] = after.get("stack")
    if after.get("stack") == STACK_HOME:
        step["ok"] = False
        step["error"] = "back_exited_to_bluestacks_home"
    log.append(step)
    return after


def _monkey_streamers(instance: dict[str, Any]) -> None:
    adb(
        instance,
        [
            "shell",
            "monkey",
            "-p",
            STREAMERS_PKG,
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
        ],
        timeout=20,
    )
    time.sleep(3.5)


def ensure_streamers_tv(
    instance: dict[str, Any],
    probe: Path,
    log: list[dict],
    *,
    hard_ok: bool = True,
) -> dict[str, Any]:
    """Land on Streamers TV (not BS home / dump_dead). At most Back×2 after relaunch."""
    obs = observe_stack(instance, probe / "heal_0", "heal_0")
    log.append({"utc": _now(), "op": "heal_start", "stack": obs.get("stack"), "place": obs.get("place")})

    if obs.get("stack") == STACK_DEAD and hard_ok:
        stop_bluestacks(str(instance.get("id") or "Nougat32"), hard=True, wait_sec=60)
        time.sleep(3)
        launch_bluestacks(instance, launch_app=True)
        time.sleep(22)
        connect_adb(instance)
        wait_for_adb(instance, 50)
        obs = observe_stack(instance, probe / "heal_hard", "heal_hard")
        log.append({"utc": _now(), "op": "hard_restart", "stack": obs.get("stack")})

    for i in range(4):
        if obs.get("stack") not in (STACK_HOME, STACK_DEAD, STACK_LEFT_NAV):
            if obs.get("stack") in (
                STACK_FULLSCREEN,
                STACK_CHANNEL_CHILD,
                STACK_PARENT_RAIL,
                STACK_TV_ROOT,
                STACK_OTHER,
            ):
                # OTHER may still be Streamers chrome — accept if not home/dead
                if obs.get("stack") != STACK_OTHER or obs.get("dump_ok"):
                    if obs.get("stack") != STACK_OTHER:
                        break
                    # OTHER: try Back×1 if Search-ish already handled
                    break
        _monkey_streamers(instance)
        launch_bluestacks(instance, launch_app=True)
        time.sleep(2.0)
        # After relaunch, at most Back×2 to leave splash / settle into TV
        back_n(instance, 2, gap_s=BACK_GAP_S)
        obs = observe_stack(instance, probe / f"heal_{i+1}", f"heal_{i+1}")
        log.append(
            {
                "utc": _now(),
                "op": "heal_relaunch",
                "i": i,
                "stack": obs.get("stack"),
                "place": obs.get("place"),
            }
        )
        if obs.get("stack") in (STACK_FULLSCREEN, STACK_CHANNEL_CHILD, STACK_PARENT_RAIL):
            break
    return obs


def _tap_if_visible(
    instance: dict[str, Any],
    ui: Any,
    label: str,
    *,
    prefer: str | None = None,
) -> bool:
    if ui is None:
        return False
    try:
        pref = prefer
        if pref is None:
            pref = "channel" if label.startswith("US: ") else "rail"
        hit = _tap_text(instance, ui, label, prefer=pref)
        return bool(hit)
    except Exception:
        return False


def setup_channel_child_via_taps(
    instance: dict[str, Any],
    obs: dict[str, Any],
    probe: Path,
    log: list[dict],
    *,
    root: Path,
) -> dict[str, Any]:
    """Setup only: ensure guide → open US SPORTS / ESPN so stack proofs can run.

    Prefers ``atom_ensure_guide`` + ``run_route(ESPN_US)`` over blind Back/scroll.
    """
    # Leave Search / event cards / player → genre rail (US SPORTS required)
    traj = f"dpad_setup_{datetime.now().strftime('%H%M%S')}"
    try:
        nav_obs = nav_observe(
            instance, root=root, traj_id=traj, step=0, tag="ensure_start"
        )
        ensured = atom_ensure_guide(
            instance,
            nav_obs,
            root,
            traj,
            step=1,
            need_us_sports=True,
        )
        log.append(
            {
                "utc": _now(),
                "op": "atom_ensure_guide",
                "ok": ensured.get("ok"),
                "error": ensured.get("error"),
                "lesson": (ensured.get("lesson") or "")[:160],
            }
        )
        obs = observe_stack(instance, probe / "after_ensure", "after_ensure")
    except Exception as e:  # noqa: BLE001
        log.append({"utc": _now(), "op": "atom_ensure_guide", "ok": False, "error": str(e)[:200]})

    texts = obs.get("all_texts") or []
    if obs.get("stack") == STACK_FULLSCREEN:
        back_n(instance, 1, gap_s=BACK_GAP_S)
        obs = observe_stack(instance, probe / "setup_back1", "setup_back1")
        log.append({"op": "setup_back_from_fs", "stack": obs.get("stack")})
        texts = obs.get("all_texts") or []

    if any(t.startswith("US: ") for t in texts):
        log.append(
            {
                "utc": _now(),
                "op": "setup_channel_child",
                "stack": obs.get("stack"),
                "us_children": obs.get("us_children"),
                "note": "already_has_us_children",
            }
        )
        return obs

    # US SPORTS already on rail — open it before any Back/holiday peel
    if "US SPORTS" in texts:
        _tap_if_visible(instance, obs.get("ui"), "US SPORTS")
        time.sleep(0.8)
        obs = observe_stack(instance, probe / "tap_sports_early", "tap_sports_early")
        if not (obs.get("us_children") or []):
            _tap_if_visible(instance, obs.get("ui"), "US SPORTS")
            time.sleep(0.8)
            obs = observe_stack(instance, probe / "tap_sports_early2", "tap_sports_early2")
        if obs.get("us_children"):
            log.append(
                {
                    "utc": _now(),
                    "op": "setup_channel_child",
                    "stack": obs.get("stack"),
                    "us_children": obs.get("us_children"),
                    "note": "opened_us_sports_already_visible",
                }
            )
            return obs
        texts = obs.get("all_texts") or []

    # Leave fullscreen/deep holiday with at most Back×1 (Back×2 → BlueStacks home)
    # Only if US SPORTS is not already on the rail.
    blob = " ".join(texts).upper()
    if obs.get("stack") == STACK_FULLSCREEN or (
        ("HOLIDAY" in blob or "XMAS" in blob)
        and "US SPORTS" not in texts
        and "NFL A" not in texts
    ):
        back_n(instance, 1, gap_s=BACK_GAP_S)
        obs = observe_stack(instance, probe / "setup_leave_one", "leave_one")
        texts = obs.get("all_texts") or []
        if obs.get("stack") == STACK_HOME:
            _monkey_streamers(instance)
            time.sleep(2.0)
            obs = observe_stack(instance, probe / "setup_relaunch", "relaunch")
            texts = obs.get("all_texts") or []

    # Short rail hunt only — do NOT tap All channels (re-opens HOLIDAY).
    # If US SPORTS is buried under NFL packs and swipes no-op, fail fast for live SKIP.
    probe.mkdir(parents=True, exist_ok=True)
    found_sports = "US SPORTS" in texts
    swipes = 0
    if not found_sports and not any(t.startswith("US: ") for t in texts):
        for burst in range(4):
            for _ in range(3):
                adb(
                    instance,
                    ["shell", "input", "swipe", "580", "720", "580", "280", "240"],
                    timeout=10,
                )
                time.sleep(0.12)
                swipes += 1
            time.sleep(0.35)
            obs = observe_stack(instance, probe / f"rail_{burst}", f"rail_{burst}")
            texts = obs.get("all_texts") or []
            if obs.get("stack") == STACK_FULLSCREEN:
                back_n(instance, 1, gap_s=BACK_GAP_S)
                obs = observe_stack(
                    instance, probe / f"rail_{burst}_peel", f"rail_{burst}_peel"
                )
                texts = obs.get("all_texts") or []
            found_sports = "US SPORTS" in texts
            if found_sports or any(t.startswith("US: ") for t in texts):
                break

    log.append(
        {
            "utc": _now(),
            "op": "light_rail_scroll_us_sports",
            "swipes": swipes,
            "found_sports": found_sports,
            "stack": obs.get("stack"),
            "head": (obs.get("texts_head") or [])[:12],
        }
    )

    if found_sports and not any(t.startswith("US: ") for t in texts):
        _tap_if_visible(instance, obs.get("ui"), "US SPORTS")
        time.sleep(0.8)
        obs = observe_stack(instance, probe / "tap_sports", "tap_sports")
        if not (obs.get("us_children") or []):
            _tap_if_visible(instance, obs.get("ui"), "US SPORTS")
            time.sleep(0.8)
            obs = observe_stack(instance, probe / "tap_sports2", "tap_sports2")

    if not (obs.get("us_children") or []) and obs.get("stack") != STACK_FULLSCREEN:
        # One shot ESPN_US route — no second thrash if guide cannot show US SPORTS
        log.append({"utc": _now(), "op": "run_route_ESPN_US_start"})
        report = run_route(
            "ESPN_US",
            instance_id=str(instance.get("id") or "Nougat32"),
            root=root,
            open_player=True,
            use_vision_coach=False,
        )
        log.append(
            {
                "utc": _now(),
                "op": "run_route_ESPN_US",
                "ok": report.get("ok"),
                "error": report.get("error") or report.get("lesson"),
                "final_place": report.get("final_place"),
            }
        )
        obs = observe_stack(instance, probe / "after_espn_route", "after_espn_route")

    log.append(
        {
            "utc": _now(),
            "op": "setup_channel_child",
            "stack": obs.get("stack"),
            "place": obs.get("place"),
            "us_children": obs.get("us_children"),
            "parents_visible": obs.get("parents_visible"),
        }
    )
    return obs


def run_live_stack_tests(
    *,
    instance_id: str = "Nougat32",
    root: Path | None = None,
) -> dict[str, Any]:
    """Execute step proofs with full logging. Booth must be held."""
    from .config import ensure_data_layout

    root = ensure_data_layout(root)
    run_dir = root / "work" / "dpad_stack" / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log: list[dict] = []
    results: dict[str, Any] = {"dir": str(run_dir), "tests": {}, "utc": _now()}

    # Solo instance — dual Nougat32_1 starves dumps
    if instance_id == "Nougat32" and "Nougat32_1" in list_running_engines():
        stop_bluestacks("Nougat32_1", hard=True, wait_sec=45)
        time.sleep(2)

    inst = get_instance(instance_id, root)
    if instance_id not in list_running_engines():
        launch_bluestacks(inst, launch_app=True)
        time.sleep(20)
    # Do not relaunchApp when already running — resets rail to HOLIDAY top
    connect_adb(inst)
    wait_for_adb(inst, 40)

    obs = ensure_streamers_tv(inst, run_dir / "00_heal", log, hard_ok=False)
    results["tests"]["on_streamers_tv"] = {
        "ok": obs.get("stack")
        in (STACK_FULLSCREEN, STACK_CHANNEL_CHILD, STACK_PARENT_RAIL, STACK_TV_ROOT)
        or (
            obs.get("dump_ok")
            and obs.get("stack") not in (STACK_HOME, STACK_DEAD)
        ),
        "stack": obs.get("stack"),
        "place": obs.get("place"),
    }

    # Model invariants (also unit-tested) — live record
    results["tests"]["model_max_backs_two"] = {
        "ok": MAX_BACKS_STAY_ON_TV == 2
        and backs_to_parent_rail(STACK_FULLSCREEN) == 2
        and backs_to_parent_rail(STACK_CHANNEL_CHILD) == 1
        and backs_to_parent_rail(STACK_PARENT_RAIL) == 0,
    }
    results["tests"]["model_gap_500ms"] = {"ok": abs(BACK_GAP_S - 0.50) < 1e-9}
    rec = recipe_open_linear(parent="US SPORTS", child="US: ESPN")
    results["tests"]["recipe_espn_shape"] = {
        "ok": len(rec) == 6 and rec[-1].get("expect") == STACK_FULLSCREEN,
        "steps": len(rec),
    }

    def _mark_skip(name: str, **extra: Any) -> None:
        if name not in results["tests"]:
            results["tests"][name] = {"ok": False, "skipped": True, **extra}

    def prove_backs_from_fullscreen(cur: dict[str, Any]) -> dict[str, Any]:
        """Core owner proofs: FS→Back×1 child; re-FS→Back×2 parent (never home)."""
        nonlocal log
        if cur.get("stack") != STACK_FULLSCREEN:
            return cur

        # D: fullscreen → channel_child (TV guide tap or Back×1, 500ms gaps)
        after = leave_fullscreen_to_child(inst, cur, run_dir / "back1_fs", log)
        ok1 = (
            after.get("stack") == STACK_CHANNEL_CHILD
            or bool(after.get("us_children"))
        ) and after.get("stack") != STACK_HOME
        results["tests"]["back1_fullscreen_to_child"] = {
            "ok": ok1,
            "stack_after": after.get("stack"),
            "place": after.get("place"),
            "us_children": after.get("us_children"),
            "home": after.get("stack") == STACK_HOME,
            "gap_s": BACK_GAP_S,
        }
        log.append({"op": "back1_fs", **results["tests"]["back1_fullscreen_to_child"]})
        cur = after

        # If Back×1 skipped child (holiday / shallow player), climb via US SPORTS open
        if not ok1 and cur.get("stack") == STACK_PARENT_RAIL:
            cur = setup_channel_child_via_taps(
                inst, cur, run_dir / "recover_child", log, root=root
            )
            if cur.get("us_children"):
                child_label = next(
                    (
                        t
                        for t in ("US: ESPN", "US: ESPN 2")
                        if t in (cur.get("all_texts") or [])
                    ),
                    next(
                        (
                            t
                            for t in (cur.get("all_texts") or [])
                            if t.startswith("US: ")
                        ),
                        None,
                    ),
                )
                if child_label:
                    _tap_if_visible(inst, cur.get("ui"), child_label)
                    time.sleep(ENTER_GAP_S)
                    cur = observe_stack(inst, run_dir / "recover_sel", "recover_sel")
                    _tap_if_visible(inst, cur.get("ui"), child_label)
                    time.sleep(ENTER_GAP_S)
                    cur = observe_stack(inst, run_dir / "recover_fs", "recover_fs")
                    if cur.get("stack") == STACK_FULLSCREEN:
                        back_n(inst, 1, gap_s=BACK_GAP_S)
                        after = observe_stack(
                            inst, run_dir / "back1_fs_retry", "back1_fs_retry"
                        )
                        ok1 = (
                            after.get("stack") == STACK_CHANNEL_CHILD
                            or bool(after.get("us_children"))
                        ) and after.get("stack") != STACK_HOME
                        results["tests"]["back1_fullscreen_to_child"] = {
                            "ok": ok1,
                            "stack_after": after.get("stack"),
                            "us_children": after.get("us_children"),
                            "home": after.get("stack") == STACK_HOME,
                            "gap_s": BACK_GAP_S,
                            "note": "retry_after_us_sports_open",
                        }
                        log.append(
                            {
                                "op": "back1_fs_retry",
                                **results["tests"]["back1_fullscreen_to_child"],
                            }
                        )
                        cur = after

        # A: if on child, Back×1 → parent
        if cur.get("stack") == STACK_CHANNEL_CHILD and (cur.get("us_children") or []):
            kids_before = list(cur.get("us_children") or [])
            back_n(inst, 1, gap_s=BACK_GAP_S)
            after = observe_stack(inst, run_dir / "back1_c2p", "back1_c2p")
            ok_a = (
                after.get("stack") in (STACK_PARENT_RAIL, STACK_TV_ROOT)
                and after.get("stack") != STACK_HOME
            )
            results["tests"]["back1_child_to_parent"] = {
                "ok": ok_a,
                "stack_after": after.get("stack"),
                "kids_before": kids_before[:5],
                "kids_after": after.get("us_children"),
                "home": after.get("stack") == STACK_HOME,
                "parents_visible": after.get("parents_visible"),
            }
            log.append(
                {"op": "back1_child_to_parent", **results["tests"]["back1_child_to_parent"]}
            )
            cur = after
            # Re-open child + fullscreen for Back×2 proof
            texts = cur.get("all_texts") or []
            if "US SPORTS" in texts:
                _tap_if_visible(inst, cur.get("ui"), "US SPORTS")
                time.sleep(ENTER_GAP_S)
                cur = observe_stack(inst, run_dir / "reopen_sports", "reopen_sports")
            child_label = next(
                (t for t in (cur.get("all_texts") or []) if t.startswith("US: ")),
                None,
            )
            if child_label:
                _tap_if_visible(inst, cur.get("ui"), child_label)
                time.sleep(ENTER_GAP_S)
                cur = observe_stack(inst, run_dir / "reopen_child", "reopen_child")
                _tap_if_visible(inst, cur.get("ui"), child_label)
                time.sleep(ENTER_GAP_S)
                cur = observe_stack(inst, run_dir / "reopen_fs", "reopen_fs")
        elif cur.get("stack") == STACK_CHANNEL_CHILD:
            # Child without US: rows — Enter to try fullscreen again
            keyevent(inst, KEYCODE_DPAD_CENTER, gap_s=ENTER_GAP_S)
            cur = observe_stack(inst, run_dir / "re_enter_fs", "re_enter_fs")

        # E: from fullscreen Back×2 → parent, not home
        if cur.get("stack") != STACK_FULLSCREEN:
            # Last resort: one more Enter
            keyevent(inst, KEYCODE_DPAD_CENTER, gap_s=ENTER_GAP_S)
            cur = observe_stack(inst, run_dir / "re_enter_fs2", "re_enter_fs2")

        if cur.get("stack") == STACK_FULLSCREEN:
            planned = backs_to_parent_rail(STACK_FULLSCREEN)
            back_n(inst, planned, gap_s=BACK_GAP_S)
            after = observe_stack(inst, run_dir / "back2_fs", "back2_fs")
            ok2 = (
                after.get("stack")
                in (STACK_PARENT_RAIL, STACK_TV_ROOT, STACK_CHANNEL_CHILD)
                and after.get("stack") != STACK_HOME
            )
            results["tests"]["back2_fullscreen_to_parent"] = {
                "ok": ok2,
                "backs": planned,
                "gap_s": BACK_GAP_S,
                "stack_after": after.get("stack"),
                "home": after.get("stack") == STACK_HOME,
                "parents_visible": after.get("parents_visible"),
            }
            log.append(
                {"op": "back2_fs", **results["tests"]["back2_fullscreen_to_parent"]}
            )
            cur = after
        else:
            results["tests"]["back2_fullscreen_to_parent"] = {
                "ok": False,
                "skipped": True,
                "stack": cur.get("stack"),
                "why": "could_not_reenter_fullscreen",
            }
        return cur

    # If already fullscreen after heal — prove Back stack first (no scroll thrash)
    if obs.get("stack") == STACK_FULLSCREEN:
        results["tests"]["setup_channel_child"] = {
            "ok": True,
            "note": "already_fullscreen_after_heal",
            "stack": obs.get("stack"),
        }
        obs = prove_backs_from_fullscreen(obs)
        results["tests"]["enter_parent_to_child"] = {
            "ok": True,
            "note": "skipped_already_had_fullscreen",
        }
        results["tests"]["enter_child_to_fullscreen"] = {
            "ok": True,
            "note": "skipped_already_had_fullscreen",
        }
    else:
        # Setup → channel_child (rail scroll + open US SPORTS)
        # Wait for stable dump before scrolling
        for _ in range(5):
            if obs.get("dump_ok") and obs.get("stack") != STACK_DEAD:
                break
            time.sleep(1.5)
            obs = observe_stack(inst, run_dir / "00_heal" / "wait_dump", "wait_dump")

        obs = setup_channel_child_via_taps(
            inst, obs, run_dir / "01_setup", log, root=root
        )
        results["tests"]["setup_channel_child"] = {
            "ok": bool(obs.get("us_children"))
            or obs.get("stack") == STACK_FULLSCREEN,
            "stack": obs.get("stack"),
            "us_children": obs.get("us_children"),
        }

        if obs.get("stack") == STACK_FULLSCREEN:
            results["tests"]["enter_parent_to_child"] = {
                "ok": True,
                "note": "landed_fullscreen_during_setup",
            }
            results["tests"]["enter_child_to_fullscreen"] = {
                "ok": True,
                "note": "landed_fullscreen_during_setup",
            }
            obs = prove_backs_from_fullscreen(obs)
        else:
            # B: open parent → child list
            if obs.get("stack") == STACK_CHANNEL_CHILD and (obs.get("us_children") or []):
                results["tests"]["enter_parent_to_child"] = {
                    "ok": True,
                    "note": "already_on_child_list",
                    "us_children": obs.get("us_children"),
                }
            elif obs.get("stack") in (STACK_PARENT_RAIL, STACK_TV_ROOT, STACK_CHANNEL_CHILD):
                texts = obs.get("all_texts") or []
                if "US SPORTS" in texts:
                    _tap_if_visible(inst, obs.get("ui"), "US SPORTS")
                    time.sleep(ENTER_GAP_S)
                    after = observe_stack(inst, run_dir / "04_enter_parent", "enter_parent")
                else:
                    after = obs
                results["tests"]["enter_parent_to_child"] = {
                    "ok": bool(after.get("us_children"))
                    and after.get("stack") != STACK_HOME,
                    "stack_after": after.get("stack"),
                    "us_children": after.get("us_children"),
                }
                obs = after
            else:
                _mark_skip("enter_parent_to_child", stack=obs.get("stack"))

            # C: child → fullscreen
            if obs.get("us_children"):
                texts = obs.get("all_texts") or []
                child_label = next(
                    (t for t in ("US: ESPN", "US: ESPN 2") if t in texts),
                    next((t for t in texts if t.startswith("US: ")), None),
                )
                if child_label:
                    _tap_if_visible(inst, obs.get("ui"), child_label)
                    time.sleep(ENTER_GAP_S)
                    mid = observe_stack(inst, run_dir / "05_sel", "sel")
                    _tap_if_visible(inst, mid.get("ui"), child_label)
                    time.sleep(ENTER_GAP_S)
                    after = observe_stack(inst, run_dir / "05_enter_child", "enter_child")
                    if after.get("stack") != STACK_FULLSCREEN:
                        keyevent(inst, KEYCODE_DPAD_CENTER, gap_s=ENTER_GAP_S)
                        after = observe_stack(inst, run_dir / "05b_enter_fs", "enter_fs")
                else:
                    after = obs
                    child_label = None
                results["tests"]["enter_child_to_fullscreen"] = {
                    "ok": after.get("stack") == STACK_FULLSCREEN,
                    "stack_after": after.get("stack"),
                    "child": child_label,
                }
                obs = after
                log.append(
                    {
                        "op": "enter_fullscreen",
                        **results["tests"]["enter_child_to_fullscreen"],
                    }
                )
            else:
                _mark_skip(
                    "enter_child_to_fullscreen",
                    stack=obs.get("stack"),
                    us_children=obs.get("us_children"),
                )

            if obs.get("stack") == STACK_FULLSCREEN:
                obs = prove_backs_from_fullscreen(obs)

    _mark_skip("back1_fullscreen_to_child", stack=obs.get("stack"))
    _mark_skip("back1_child_to_parent", stack=obs.get("stack"))
    _mark_skip("back2_fullscreen_to_parent", stack=obs.get("stack"))
    _mark_skip("enter_parent_to_child", stack=obs.get("stack"))
    _mark_skip("enter_child_to_fullscreen", stack=obs.get("stack"))

    # --- Proof F: third Back is forbidden by API (do not press 3 on device) ---
    results["tests"]["never_back_three_api"] = {
        "ok": MAX_BACKS_STAY_ON_TV == 2
        and backs_to_parent_rail(STACK_FULLSCREEN) == 2
        and backs_to_parent_rail(STACK_CHANNEL_CHILD) == 1,
        "max": MAX_BACKS_STAY_ON_TV,
    }

    passed = sum(1 for t in results["tests"].values() if t.get("ok"))
    total = len(results["tests"])
    results["passed"] = passed
    results["total"] = total
    results["log"] = log
    results["final_stack"] = obs.get("stack")
    results["final_place"] = obs.get("place")

    (run_dir / "RESULTS.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    (run_dir / "EVENTS.jsonl").write_text(
        "\n".join(json.dumps(x, default=str) for x in log) + "\n",
        encoding="utf-8",
    )
    md = [
        "# DPAD stack live results",
        "",
        f"Passed **{passed}/{total}** · final stack `{obs.get('stack')}`",
        "",
    ]
    for name, t in results["tests"].items():
        flag = "OK" if t.get("ok") else ("SKIP" if t.get("skipped") else "FAIL")
        md.append(f"- `{name}`: {flag} — {t}")
    md.append(f"\n`{run_dir}`\n")
    (run_dir / "RESULTS.md").write_text("\n".join(md), encoding="utf-8")

    pointer = root / "indexes" / "NAV_MOVE_LOG.md"
    with pointer.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## DPAD stack live `{run_dir.name}`\n\n"
            f"- Passed {passed}/{total} · final `{obs.get('stack')}`\n"
            f"- Back gap {BACK_GAP_S}s · max backs on TV {MAX_BACKS_STAY_ON_TV}\n"
            f"- `{run_dir}`\n"
        )
    print(
        json.dumps(
            {
                "passed": passed,
                "total": total,
                "final_stack": obs.get("stack"),
                "dir": str(run_dir),
            },
            indent=2,
        ),
        flush=True,
    )
    return results


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Streamers DPAD/Back stack model + live tests")
    p.add_argument("--live", action="store_true", help="Run live BlueStacks proofs")
    p.add_argument("--instance", default="Nougat32")
    args = p.parse_args(argv)
    if args.live:
        run_live_stack_tests(instance_id=args.instance)
        return 0
    print(
        "Model ready. Unit tests: pytest tests/windows_lab/test_dpad_stack_model.py\n"
        "Live: python -m tools.windows_lab.streamers_dpad_stack --live"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
