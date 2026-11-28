"""Wander Streamers UI like a macro recorder — log every move, hunt 20 channels.

Booth must be held. One instance. No schedule/capture.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.instances import adb, connect_adb, get_instance, wait_for_adb
from tools.windows_lab.streamers_nav import (
    classify_place,
    _section_open_confirmed,
    _wrong_us_parent,
)
from tools.windows_lab.streamers_open import _tap_text, _texts
from tools.windows_lab.ui_dump import dump_ui_soft

IID = "Nougat32"

# 20 concrete destinations — mix of taught linears + siblings + other parents.
TARGETS = [
    "US: ESPN",
    "US: ESPN 2",
    "US: FOX NEWS",
    "US: CNN",
    "US: TNT",
    "US: MSNBC",
    "US: CNBC",
    "US: HLN",
    "US: NEWSMAX",
    "US: TBS",
    "US: USA NETWORK",
    "US: FX",
    "US: AMC",
    "US: DISCOVERY",
    "US: HISTORY",
    "US: FOOD NETWORK",
    "US: HGTV",
    "US: SYFY",
    "US: BRAVO",
    "US: MTV",
]

PARENTS_TO_TRY = [
    "US SPORTS",
    "US NEWS",
    "US ENTERTAINMENT",
    "US DOCUMENTARY",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _inst():
    inst = get_instance(IID)
    connect_adb(inst)
    wait_for_adb(inst, seconds=20)
    return inst


class WanderLog:
    def __init__(self, root: Path):
        self.root = root
        self.dir = root / "work" / "ui_wander" / f"run_{datetime.now().strftime('%Y%m%dT%H%M%SZ')}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.dir / "MOVES.jsonl"
        self.wrong_path = self.dir / "WRONG_ACTIONS.jsonl"
        self.summary_path = self.dir / "SUMMARY.json"
        self.model_path = self.dir / "UI_MODEL.md"
        self.n = 0
        self.found: dict[str, dict] = {}
        self.stuck: list[dict] = []
        self.wrong_actions: list[dict] = []
        self.move_effects: dict[str, list[str]] = {}

    def observe(self, tag: str) -> dict[str, Any]:
        inst = _inst()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)[:80]
        probe = self.dir / f"{self.n:03d}_{safe}"
        probe.mkdir(parents=True, exist_ok=True)
        adb = __import__("tools.windows_lab.instances", fromlist=["adb"]).adb
        # Dump first, then screencap — frame must match the tree we classify on.
        # (screencap-before-dump raced: guide pixels + Search tree → false Back.)
        ui = dump_ui_soft(inst, probe / "ui.xml", caller="ui_wander")
        texts = _texts(ui) if ui is not None else []
        place = classify_place(texts)
        adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_wander.png"], timeout=20)
        adb(inst, ["pull", "/sdcard/ohush_wander.png", str(probe / "frame.png")], timeout=20)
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
                "US KIDS",
                "HOLIDAY SECTION",
                "NFL A",
                "NFL Y",
                "NFL T",
                "All channels",
                "Favorites",
            )
        ]
        return {
            "place": place.get("place"),
            "evidence": place.get("evidence"),
            "parents_visible": parents,
            "dashed": dashed[:8],
            "wrong_parent": _wrong_us_parent(texts),
            "us_sports_grid": _section_open_confirmed(texts, "US SPORTS"),
            "us_news_grid": _section_open_confirmed(texts, "US NEWS"),
            "us_ent_grid": _section_open_confirmed(texts, "US ENTERTAINMENT"),
            "us_children": us[:30],
            "texts_head": texts[:35],
            "all_texts": texts,
            "ui": ui,
            "frame": str(probe / "frame.png"),
            "xml": str(probe / "ui.xml"),
            "probe": str(probe),
        }

    def mark_wrong(
        self,
        *,
        move_i: int,
        move: str,
        intent: str,
        reasons: list[str],
        params: dict | None,
        before: dict,
        after: dict,
        frame: str | None = None,
    ) -> None:
        row = {
            "i": move_i,
            "utc": _now(),
            "move": move,
            "intent": intent,
            "reasons": reasons,
            "params": params or {},
            "place_before": before.get("place"),
            "place_after": after.get("place"),
            "parents_before": before.get("parents_visible"),
            "parents_after": after.get("parents_visible"),
            "dashed_before": before.get("dashed"),
            "dashed_after": after.get("dashed"),
            "frame": frame or after.get("frame") or before.get("frame"),
        }
        self.wrong_actions.append(row)
        with self.wrong_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        print(
            f"  !!! WRONG_ACTION move={move_i} {move} intent={intent!r} :: {'; '.join(reasons)}",
            flush=True,
        )

    def record_move(
        self,
        *,
        move: str,
        params: dict | None,
        before: dict,
        after: dict,
        ok: bool,
        note: str = "",
        raw: dict | None = None,
        intent: str = "",
        wrong_reasons: list[str] | None = None,
    ) -> dict:
        self.n += 1
        effect = (
            f"{before.get('place')} → {after.get('place')}; "
            f"parents {before.get('parents_visible')} → {after.get('parents_visible')}; "
            f"dashed {before.get('dashed')} → {after.get('dashed')}"
        )
        reasons = list(wrong_reasons or [])
        row = {
            "i": self.n,
            "utc": _now(),
            "move": move,
            "params": params or {},
            "ok": ok,
            "note": note,
            "intent": intent or (params or {}).get("label") or (params or {}).get("kind") or move,
            "wrong": bool(reasons) or (not ok and move in ("tap_text", "swipe", "keyevent_open")),
            "wrong_reasons": reasons,
            "before": {k: before[k] for k in before if k not in ("ui", "all_texts")},
            "after": {k: after[k] for k in after if k not in ("ui", "all_texts")},
            "effect": effect,
            "raw": raw,
        }
        with self.jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        self.move_effects.setdefault(move, []).append(effect + (f" | {note}" if note else ""))
        flag = " WRONG" if row["wrong"] else ""
        print(f"[{self.n}] {move} {params or {}} :: {effect} :: ok={ok}{flag} {note}", flush=True)
        if row["wrong"]:
            self.mark_wrong(
                move_i=self.n,
                move=move,
                intent=str(row["intent"]),
                reasons=reasons or ([note] if note else ["ok=false"]),
                params=params,
                before=before,
                after=after,
            )
        return row

    def mark_found(self, channel: str, how: str, after: dict) -> None:
        if channel in self.found:
            return
        self.found[channel] = {
            "how": how,
            "place": after.get("place"),
            "parents": after.get("parents_visible"),
            "frame": after.get("frame"),
            "move_i": self.n,
            "utc": _now(),
        }
        print(f"  *** FOUND {len(self.found)}/20: {channel} via {how}", flush=True)

    def mark_stuck(self, goal: str, why: str, obs: dict) -> None:
        self.stuck.append(
            {
                "goal": goal,
                "why": why,
                "place": obs.get("place"),
                "parents": obs.get("parents_visible"),
                "dashed": obs.get("dashed"),
                "frame": obs.get("frame"),
                "move_i": self.n,
                "utc": _now(),
            }
        )
        print(f"  !!! STUCK goal={goal!r} why={why}", flush=True)

    def write_model(self) -> None:
        lines = [
            "# Streamers UI model (wander macro)",
            "",
            f"Updated `{_now()}` · instance `{IID}` · moves `{self.n}`",
            "",
            f"Found **{len(self.found)}/20** targets. Stuck events: **{len(self.stuck)}**.",
            "",
            "## Move → observed effects",
            "",
        ]
        for move, effects in self.move_effects.items():
            lines.append(f"### `{move}`")
            for e in effects[-12:]:
                lines.append(f"- {e}")
            lines.append("")
        lines.append("## Channels found")
        lines.append("")
        for ch, info in self.found.items():
            lines.append(
                f"- **{ch}** via `{info['how']}` @ move {info['move_i']} "
                f"place={info['place']} parents={info['parents']}"
            )
        lines.append("")
        lines.append("## Stuck")
        lines.append("")
        if not self.stuck:
            lines.append("(none yet)")
        for s in self.stuck:
            lines.append(
                f"- goal `{s['goal']}` — {s['why']} "
                f"(place={s['place']} parents={s['parents']} dashed={s['dashed']})"
            )
        lines.append("")
        lines.append("## Wrong actions (single click/swipe failures)")
        lines.append("")
        if not self.wrong_actions:
            lines.append("(none flagged)")
        for w in self.wrong_actions:
            lines.append(
                f"- move `{w['i']}` `{w['move']}` intent `{w['intent']}` — "
                f"{'; '.join(w['reasons'])} "
                f"({w['place_before']}→{w['place_after']})"
            )
        lines.append("")
        lines.append(f"Raw moves: `{self.jsonl}`")
        lines.append(f"Wrong log: `{self.wrong_path}`")
        self.model_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.summary_path.write_text(
            json.dumps(
                {
                    "found": self.found,
                    "stuck": self.stuck,
                    "wrong_actions": self.wrong_actions,
                    "wrong_n": len(self.wrong_actions),
                    "moves": self.n,
                    "targets": TARGETS,
                    "dir": str(self.dir),
                },
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )


def do_back(log: WanderLog, before: dict) -> dict:
    inst = _inst()
    adb = __import__("tools.windows_lab.instances", fromlist=["adb"]).adb
    adb(inst, ["shell", "input", "keyevent", "4"], timeout=10)
    time.sleep(0.85)
    after = log.observe("after_back")
    log.record_move(move="back", params={}, before=before, after=after, ok=True, note="keyevent 4")
    return after


_SEARCH_BAN = {
    "search",
    "search history",
    "channels",
    "programs",
    "movies",
    "tv",
    "shows",
}


def _parse_xy(params: dict | None) -> tuple[int | None, int | None]:
    xy = (params or {}).get("xy") or []
    if isinstance(xy, (list, tuple)) and len(xy) >= 2:
        try:
            return int(xy[0]), int(xy[1])
        except (TypeError, ValueError):
            return None, None
    return None, None


def judge_tap(
    *,
    label: str,
    prefer: str,
    tap_info: dict | None,
    before: dict,
    after: dict,
) -> list[str]:
    """Flag a single tap that was the wrong action (even if something 'happened')."""
    reasons: list[str] = []
    if not tap_info:
        reasons.append("tap_miss_no_bounds")
        return reasons

    matched = str(tap_info.get("text") or "")
    if matched and matched != label and label not in matched:
        reasons.append(f"matched_text_mismatch:{matched!r}")

    x, y = None, None
    xy = tap_info.get("xy") or []
    if isinstance(xy, (list, tuple)) and len(xy) >= 2:
        try:
            x, y = int(xy[0]), int(xy[1])
        except (TypeError, ValueError):
            x, y = None, None

    # Forbidden / chrome zones
    if y is not None and y < 60:
        reasons.append(f"tap_in_top_chrome_y={y}")
    if x is not None and x < 80 and y is not None and y < 120:
        reasons.append(f"tap_near_search_chrome_xy={x},{y}")

    if prefer == "channel" or label.startswith("US: "):
        # Title col shifts left when genre rail is collapsed (~180) vs open (~420+).
        if x is not None and not (160 <= x <= 800):
            reasons.append(f"channel_tap_outside_title_col_x={x}")
        if y is not None and y < 80:
            reasons.append(f"channel_tap_too_high_y={y}")
        # EPG program cells are ~x900 — never a channel open.
        if x is not None and x >= 850:
            reasons.append(f"channel_tap_looks_like_epg_x={x}")
    elif prefer == "rail":
        # Rail labels ~40–380 OR in-grid section header ~400–800 (not EPG ~900+)
        if x is not None and x > 900:
            reasons.append(f"rail_tap_in_epg_x={x}")
        if y is not None and y < 60:
            reasons.append(f"rail_tap_top_badge_y={y}")

    place_after = after.get("place")
    if place_after in ("search_ui", "search_hub"):
        reasons.append("opened_search")
    if place_after == "bluestacks_home":
        reasons.append("exited_to_bluestacks_home")
    if _is_player_osd(after.get("all_texts") or []) and label.startswith("US ") and not label.startswith("US: "):
        # Parent open should land dashed grid, not player OSD
        if not after.get("dashed") and not after.get("us_children"):
            reasons.append("parent_tap_landed_player_osd")

    # Intent: channel tap should keep/show that channel in texts after
    if label.startswith("US: "):
        texts = after.get("all_texts") or after.get("texts_head") or []
        if label not in texts and not any(label.upper() == str(t).upper() for t in texts):
            # Still OK if we punched into player for that channel
            if place_after not in ("player", "player_or_blank"):
                reasons.append("channel_label_gone_after_tap")

    # Intent: parent tap should produce dashed header or children
    if label.startswith("US ") and not label.startswith("US: "):
        dashed_ok = any(label in d for d in (after.get("dashed") or []))
        if not dashed_ok and not after.get("us_children") and place_after not in ("player",):
            # Soft: rail may need a beat — only flag if we clearly left guide
            if place_after in ("search_ui", "bluestacks_home", "dump_dead"):
                reasons.append("parent_tap_lost_guide")

    return reasons


def judge_swipe(*, kind: str, before: dict, after: dict) -> list[str]:
    reasons: list[str] = []
    place_after = after.get("place")
    if place_after in ("search_ui", "search_hub"):
        reasons.append("swipe_opened_search")
    if place_after == "bluestacks_home":
        reasons.append("swipe_exited_to_home")
    if kind.startswith("grid") and place_after == "player" and before.get("place") in (
        "section_grid",
        "guide_rail",
    ):
        reasons.append("grid_swipe_fell_into_player")
    return reasons


def do_tap_label(log: WanderLog, before: dict, label: str, *, contains: bool = False) -> dict:
    # Owner ban: never tap Search chrome / search result tabs.
    if label.strip().lower() in _SEARCH_BAN or label.strip().lower().startswith("search"):
        after = before
        log.record_move(
            move="tap_text_refused",
            params={"label": label},
            before=before,
            after=after,
            ok=False,
            note="SEARCH_BAN — never use Search to pick streams",
        )
        return after
    inst = _inst()
    ui = before.get("ui")
    prefer = "channel" if label.startswith("US: ") else "rail"
    if label in ("All channels", "Favorites"):
        prefer = "rail"
    tap_info: dict | None = None
    if ui is not None:
        tap_info = _tap_text(inst, ui, label, contains=contains, prefer=prefer)
    time.sleep(1.2)
    after = log.observe(f"after_tap_{label.replace(' ', '_')[:40]}")
    tap_params = {
        "label": label,
        "contains": contains,
        "prefer": prefer,
        "xy": (tap_info or {}).get("xy"),
        "bounds": (tap_info or {}).get("bounds"),
        "matched_text": (tap_info or {}).get("text"),
        "score": (tap_info or {}).get("score"),
        "candidates_n": (tap_info or {}).get("candidates_n"),
    }
    if after.get("place") in ("search_ui", "search_hub"):
        # Re-dump once — false search_ui previously Back'd out of a real US NEWS grid.
        time.sleep(0.8)
        after2 = log.observe(f"recheck_after_tap_{label.replace(' ', '_')[:40]}")
        # Only keep the recheck if guide anchors appear (dashed / All channels).
        # Bare US: rows can be Search hits — still ban.
        if after2.get("place") not in ("search_ui", "search_hub") or after2.get("dashed") or (
            "All channels" in (after2.get("parents_visible") or [])
        ):
            after = after2
        else:
            reasons = judge_tap(
                label=label, prefer=prefer, tap_info=tap_info, before=before, after=after2
            )
            if "opened_search" not in reasons:
                reasons.append("opened_search")
            log.record_move(
                move="tap_text",
                params=tap_params,
                before=before,
                after=after2,
                ok=False,
                note="LANDED_SEARCH — backing out; Search banned",
                raw=tap_info,
                intent=f"tap:{label}",
                wrong_reasons=reasons,
            )
            return leave_search_if_needed(log, after2)
    reasons = judge_tap(
        label=label, prefer=prefer, tap_info=tap_info, before=before, after=after
    )
    log.record_move(
        move="tap_text",
        params=tap_params,
        before=before,
        after=after,
        ok=bool(tap_info) and not reasons,
        note=(
            f"tap xy={tap_params.get('xy')} bounds={tap_params.get('bounds')}"
            if tap_info
            else "tap MISS — label not in dump bounds"
        ),
        raw=tap_info,
        intent=f"tap:{label}",
        wrong_reasons=reasons,
    )
    return after


def do_swipe(log: WanderLog, before: dict, *, kind: str) -> dict:
    """kind: rail_up, rail_down, grid_up, grid_down, grid_topish"""
    inst = _inst()
    adb = __import__("tools.windows_lab.instances", fromlist=["adb"]).adb
    # Rail ~160. Channel title col ~520. Do NOT end swipes near y≈300 — that
    # opened real Search (history overlay). Medium steps only, like open_row.
    swipes = {
        "rail_down": ("160", "720", "160", "380", "350"),
        "rail_up": ("160", "380", "160", "720", "350"),
        # Fine steps only — long 420↔780 flings have exited to BlueStacks home.
        "grid_down": ("520", "700", "520", "480", "280"),  # later channels
        "grid_up": ("520", "480", "520", "700", "280"),  # earlier channels
        "grid_focus": None,
    }
    if kind == "grid_focus":
        # NEVER tap_xy to "focus" — (420,520) and (420,680) both hit Search on this
        # layout. Focus the channel list by swiping the title column only.
        adb(inst, ["shell", "input", "swipe", "420", "700", "420", "680", "120"], timeout=10)
        time.sleep(0.35)
        after = log.observe("after_grid_focus_swipe")
        log.record_move(
            move="swipe",
            params={"kind": "grid_focus_nudge", "why": "focus channel col without Search"},
            before=before,
            after=after,
            ok=after.get("place") not in ("search_ui", "search_hub"),
            note=f"place_after={after.get('place')}",
        )
        if after.get("place") in ("search_ui", "search_hub"):
            after = leave_search_if_needed(log, after)
        return after
    x1, y1, x2, y2, dur = swipes[kind]
    adb(inst, ["shell", "input", "swipe", x1, y1, x2, y2, dur], timeout=10)
    time.sleep(0.55)
    after = log.observe(f"after_{kind}")
    reasons = judge_swipe(kind=kind, before=before, after=after)
    log.record_move(
        move="swipe",
        params={"kind": kind, "coords": [x1, y1, x2, y2, dur]},
        before=before,
        after=after,
        ok=not reasons,
        note=f"list_moved={before.get('texts_head') != after.get('texts_head')}",
        intent=f"swipe:{kind}",
        wrong_reasons=reasons,
    )
    return after


def visible_targets(obs: dict) -> list[str]:
    texts = obs.get("all_texts") or obs.get("texts_head") or []
    hit = []
    for t in TARGETS:
        if any(t.upper() == x.upper() for x in texts):
            hit.append(t)
    return hit


def leave_search_if_needed(log: WanderLog, obs: dict) -> dict:
    for _ in range(4):
        texts = obs.get("all_texts") or []
        if obs.get("place") in ("search_ui", "search_hub") or "Search history" in texts:
            obs = do_back(log, obs)
            continue
        break
    return obs


def _is_player_osd(texts: list[str]) -> bool:
    """Player overlay: Search / Channels list / Stereo — NOT the genre rail.

    Top-left badge ``US SPORTS`` alone is not guide chrome.
    """
    low = " | ".join(texts).lower()
    osd = ("channels list" in low or "multiview" in low) and (
        "stereo" in low or "0 ms" in low or "normal" in low
    )
    return bool(osd) and "all channels" not in low


def _on_real_guide(obs: dict) -> bool:
    texts = obs.get("all_texts") or []
    if _is_player_osd(texts):
        return False
    place = obs.get("place")
    if place not in ("section_grid", "guide_rail"):
        return False
    # Require real rail/grid anchors — not a lone parent badge on the player.
    return bool(
        "All channels" in texts
        or "Favorites" in texts
        or obs.get("dashed")
        or obs.get("us_children")
    )


def ensure_on_guide(log: WanderLog, obs: dict, *, why: str = "") -> dict:
    """Leave player / Search / home / dump_dead → guide with rail chrome.

    Never uses Search. Records every recovery atom.
    """
    from tools.windows_lab.instances import launch_bluestacks

    for i in range(10):
        obs = leave_search_if_needed(log, obs)
        place = obs.get("place")
        texts = obs.get("all_texts") or []
        on_guide = _on_real_guide(obs)
        if on_guide:
            if why:
                log.record_move(
                    move="ensure_on_guide",
                    params={"why": why, "loops": i},
                    before=obs,
                    after=obs,
                    ok=True,
                    note="already_on_guide",
                )
            return obs
        if place == "bluestacks_home":
            before = obs
            launch_bluestacks(_inst(), launch_app=True)
            time.sleep(2.5)
            obs = log.observe("after_relaunch")
            log.record_move(
                move="relaunch",
                params={"why": why or "home"},
                before=before,
                after=obs,
                ok=obs.get("place") != "bluestacks_home",
                note="am-start Streamers",
            )
            # last-channel resume → Back into guide
            continue
        if _is_player_osd(texts) or place in ("player", "player_or_blank", "unknown"):
            # Player OSD often focuses Search — Back only, never tap bottom chrome.
            obs = do_back(log, obs)
            continue
        if place == "dump_dead":
            # wake a11y without mid-screen tap
            obs = do_swipe(log, obs, kind="rail_down")
            if obs.get("place") == "dump_dead":
                before = obs
                launch_bluestacks(_inst(), launch_app=True)
                time.sleep(2.0)
                obs = log.observe("after_dead_relaunch")
                log.record_move(
                    move="relaunch",
                    params={"why": "dump_dead"},
                    before=before,
                    after=obs,
                    ok=True,
                )
            continue
        # Unknown chrome — Back once
        obs = do_back(log, obs)
    log.mark_stuck("ensure_on_guide", f"failed_after_loops why={why}", obs)
    return obs


def _alphabet_bookmark(obs: dict) -> str:
    kids = obs.get("us_children") or []
    return kids[0] if kids else ""


def hunt_in_current_grid(log: WanderLog, obs: dict, budget_swipes: int = 24) -> dict:
    """Swipe channel list only — never tap/swipe 'focus' (hits Search)."""
    obs = ensure_on_guide(log, obs, why="hunt_start")
    # Log alphabet bookmark so we know where the list is parked.
    bookmark = _alphabet_bookmark(obs)
    if bookmark:
        log.record_move(
            move="alphabet_bookmark",
            params={"first_us": bookmark, "children_head": (obs.get("us_children") or [])[:8]},
            before=obs,
            after=obs,
            ok=True,
            note=f"list parked at {bookmark}",
        )
    # If parked past ESPN cluster, scroll up first.
    scroll_up_first = False
    kids0 = " | ".join(obs.get("us_children") or []).upper()
    if any(x in kids0 for x in ("ESPN 8", "ESPNU", "ESPN U", "DEPORTES", "ESPNEWS", "FANDUEL", "FOX SOCCER")):
        if "US: ESPN" not in log.found or "US: ESPN 2" not in log.found:
            scroll_up_first = True
    for i in range(budget_swipes):
        if not _on_real_guide(obs):
            obs = ensure_on_guide(log, obs, why=f"hunt_loop_{i}")
            if not _on_real_guide(obs):
                log.mark_stuck("hunt_grid", f"lost_guide_at_swipe_{i}", obs)
                break
        hits = [ch for ch in visible_targets(obs) if ch not in log.found]
        if hits:
            ch = hits[0]
            obs2 = do_tap_label(log, obs, ch, contains=False)
            if ch in (obs2.get("all_texts") or []) or ch in visible_targets(obs2):
                log.mark_found(ch, f"tap_in_grid after {i} swipes", obs2)
            inst = _inst()
            adb = __import__("tools.windows_lab.instances", fromlist=["adb"]).adb
            before = obs2
            adb(inst, ["shell", "input", "keyevent", "23"], timeout=10)
            time.sleep(0.8)
            after = log.observe("after_keyevent23")
            open_reasons: list[str] = []
            texts_after = after.get("all_texts") or after.get("texts_head") or []
            joined = " | ".join(str(t) for t in texts_after).upper()
            if "STREAM OFFLINE" in joined or "OFFLINE" in joined:
                open_reasons.append("stream_offline")
            if after.get("place") in ("search_ui", "search_hub"):
                open_reasons.append("open_landed_search")
            if after.get("place") == "bluestacks_home":
                open_reasons.append("open_exited_home")
            # Wrong child: another US: target visible as selected? soft check via place still guide
            log.record_move(
                move="keyevent_open",
                params={"key": 23, "channel": ch},
                before=before,
                after=after,
                ok=not open_reasons,
                intent=f"open:{ch}",
                wrong_reasons=open_reasons,
                note=f"place_after={after.get('place')}",
            )
            if after.get("place") in ("player", "player_or_blank", "section_grid"):
                log.mark_found(ch, "keyevent_open", after)
            # CRITICAL: leave player → guide before next hunt swipe
            obs = do_back(log, after)
            obs = ensure_on_guide(log, obs, why=f"after_open_{ch}")
            continue
        prev = list(obs.get("us_children") or [])
        direction = "grid_up" if (scroll_up_first and i < 14) else "grid_down"
        obs = do_swipe(log, obs, kind=direction)
        obs = leave_search_if_needed(log, obs)
        if not _on_real_guide(obs):
            obs = ensure_on_guide(log, obs, why=f"after_bad_swipe_{i}")
            # recover and keep hunting — do not abort the whole parent
            continue
        # If scrolling up and we hit early alphabet (A/B) or dashed header, switch down.
        head = " | ".join(obs.get("us_children") or []).upper()
        if direction == "grid_up" and (
            any(x in head for x in ("US: AB", "US: AC", "US: AL", "US: BEIN"))
            or any("US SPORTS" in d for d in (obs.get("dashed") or []))
        ):
            scroll_up_first = False
        if list(obs.get("us_children") or []) == prev and i > 2:
            obs = do_swipe(log, obs, kind="grid_down" if direction == "grid_up" else "grid_up")
            if i > 12 and not hits:
                # stuck oscillating with no targets — stop this parent
                break
    return obs


def open_parent(log: WanderLog, obs: dict, parent: str) -> dict:
    obs = ensure_on_guide(log, obs, why=f"before_parent_{parent}")
    # Already inside this parent's grid — do not retap chrome badge.
    if any(parent in d for d in (obs.get("dashed") or [])) or (
        parent == "US SPORTS" and obs.get("us_sports_grid")
    ) or (parent == "US NEWS" and obs.get("us_news_grid")) or (
        parent == "US ENTERTAINMENT" and obs.get("us_ent_grid")
    ):
        log.record_move(
            move="open_parent_skip",
            params={"parent": parent},
            before=obs,
            after=obs,
            ok=True,
            note="already_on_parent_grid",
        )
        return obs
    # Ensure All channels / rail
    if "All channels" in (obs.get("all_texts") or []):
        obs = do_tap_label(log, obs, "All channels")
    # scroll rail until parent visible
    for i in range(16):
        texts = obs.get("all_texts") or []
        if parent in texts:
            obs = do_tap_label(log, obs, parent)
            dashed_ok = any(parent in d for d in (obs.get("dashed") or []))
            if dashed_ok or parent in (obs.get("parents_visible") or []) or obs.get(
                "us_children"
            ):
                return obs
            return obs
        prev = list(obs.get("parents_visible") or [])
        obs = do_swipe(log, obs, kind="rail_down" if i < 10 else "rail_up")
        if not _on_real_guide(obs):
            obs = ensure_on_guide(log, obs, why=f"rail_lost_{parent}")
        if (obs.get("parents_visible") or []) == prev and i > 4:
            obs = do_swipe(log, obs, kind="rail_up")
    log.mark_stuck(parent, "parent_not_on_rail_after_scroll", obs)
    return obs


def main() -> int:
    root = ensure_data_layout()
    log = WanderLog(root)
    print(f"wander dir {log.dir}", flush=True)
    print(f"targets ({len(TARGETS)}): {TARGETS}", flush=True)

    obs = log.observe("start")
    log.record_move(
        move="observe",
        params={},
        before=obs,
        after=obs,
        ok=True,
        note="baseline",
    )

    obs = ensure_on_guide(log, obs, why="start")

    # Visit parents and hunt children
    for parent in PARENTS_TO_TRY:
        if len(log.found) >= 20:
            break
        print(f"\n=== PARENT {parent} ===", flush=True)
        obs = open_parent(log, obs, parent)
        # confirm grid — rail/list swipes only; never mid-screen focus (opens Search)
        if parent == "US SPORTS" and not obs.get("us_sports_grid"):
            for _ in range(8):
                obs = do_swipe(log, obs, kind="grid_up")
                if obs.get("us_sports_grid") or obs.get("us_children"):
                    break
                if obs.get("place") not in ("section_grid", "guide_rail"):
                    obs = ensure_on_guide(log, obs, why="sports_grid_up")
                    break
        obs = hunt_in_current_grid(log, obs, budget_swipes=40)
        # Stay on guide for next parent — never Back into BlueStacks home.
        obs = ensure_on_guide(log, obs, why=f"after_hunt_{parent}")
        if "All channels" not in (obs.get("all_texts") or []) and _on_real_guide(obs):
            # Peek rail via rail swipe only — no Back from a good grid.
            obs = do_swipe(log, obs, kind="rail_up")
            obs = ensure_on_guide(log, obs, why="between_parents_rail")

    # Final report
    missing = [t for t in TARGETS if t not in log.found]
    for ch in missing:
        log.mark_stuck(ch, "never_found_in_wander", obs)

    log.write_model()
    print("\n=== DONE ===", flush=True)
    print(json.dumps({"found": list(log.found), "stuck_n": len(log.stuck), "dir": str(log.dir)}, indent=2), flush=True)
    # Append short pointer to NAV_MOVE_LOG
    pointer = root / "indexes" / "NAV_MOVE_LOG.md"
    with pointer.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n\n## Wander run `{log.dir.name}`\n\n"
            f"- Found {len(log.found)}/20 · stuck {len(log.stuck)} · moves {log.n}\n"
            f"- Model: `{log.model_path}`\n"
            f"- Moves: `{log.jsonl}`\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
