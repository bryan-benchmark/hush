"""Atomic Streamers navigation — optimized for open-model learning.

Every move is one atom: classify place → act from a *fresh* dump → reclassify.
Trajectories land in ``streamers_nav.jsonl`` with frame + texts + lesson so a
local model can learn *how* a human walks the app (not just end-state search).

Doctrine:
- Think in **parents**: TV groups from ``streamers_tv_groups.json`` are section
  parents (e.g. ``US SPORTS``). Linear nets are **children** under that parent
  (e.g. ``US: ESPN``, ``US: ESPN 2``). Open parent first, then scroll to child.
- Search is for **events** (team/show cards), not for substituting MAX SPORTS ESPN
  or sibling nets (ESPNU ≠ ESPN).
- **Owner ban (2026-11-21, locked):** Never use Search to pick linear channels —
  not as a fallback, not to "find" ESPN/FOX/CNN/TNT, not from long-press.
  Search UI has no reliable order; wrong stream is too easy. Parent→child
  rail/grid only for named linears. If any gesture lands on ``search_ui``,
  Back out immediately — never scroll/pick there. Mid-screen "focus" taps/swipes
  (e.g. x≈420) open Search; do not use them.
- Reject feeds that are wrong for the goal (e.g. ``MAX SPORTS`` when we want
  national US linear commercials).

Cold start (owner-proven 2026-11-21):
- Soft reopen (Home → am start, process alive) and hard force-close
  (am force-stop → am start, BlueStacks/app died) **both resume the last tuned
  channel/event** — often a LIVE EVENT ``Back in a Moment`` slate or player chrome.
  Neither cold-starts on All channels / the target parent.
- Hard kill often yields ``dump_dead`` on the first dump (splash); wait/heal before swipe.
- **First move after any reopen:** observe place **and which parent (if any) we are in**.
  Player / event-slate / wrong parent → leave (Back / ensure_guide) before open_section.
"""

from __future__ import annotations

import json
import re
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .instances import adb, connect_adb, get_instance, launch_bluestacks, wait_for_adb
from .streamers_open import (
    DEFAULT_INSTANCE,
    _dump_ui,
    _tap_text,
    _texts,
    load_shortcuts,
    save_shortcut,
    save_shortcuts,
)

# ---------------------------------------------------------------------------
# Learning corpus
# ---------------------------------------------------------------------------

NAV_JSONL = "streamers_nav.jsonl"
NAV_ATLAS = "NAV_ATLAS.md"
ROUTES_NAME = "streamers_nav_routes.json"

# Hard rejects when the goal is national US linear (ads/speech corpus).
REJECT_NATIONAL_LINEAR = (
    "max sports",
    "(max sports)",
    "amazon sports",
    "amzn",
    "no event available",
    "in french",
    "(in french)",
    "roku tv",  # often FAST, not national linear sports net
)

# Sibling ESPN* rows under US SPORTS — not interchangeable with US: ESPN.
REJECT_ESPN_SIBLINGS = (
    "espnu",
    "espn u",
    "espn 2",
    "espn2",
    "espn news",
    "espnews",
    "deportes",
    "the ocho",
    "espn+",
    "espn plus",
)

# Parent group ids as stored in Streamers Manage groups / tv_groups.json.
PARENT_US_SPORTS = "US SPORTS"
PARENT_US_ENTERTAINMENT = "US ENTERTAINMENT"
PARENT_US_NEWS = "US NEWS"
CHILD_US_ESPN = "US: ESPN"
CHILD_US_ESPN2 = "US: ESPN 2"
CHILD_US_TNT = "US: TNT"
CHILD_US_FOX_NEWS = "US: FOX NEWS"
CHILD_US_CNN = "US: CNN"

# Places the atlas / model should know.
PLACES = (
    "bluestacks_home",
    "streamers_welcome",
    "login",
    "player",
    "search_ui",
    "search_hub",
    "guide_rail",  # All channels / Favorites / SECTION list
    "section_grid",  # inside a named SECTION
    "unknown",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / NAV_JSONL


def atlas_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / NAV_ATLAS


def routes_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / ROUTES_NAME


def tv_groups_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "streamers_tv_groups.json"


def load_tv_groups(root: Path | None = None) -> list[str]:
    """Parent section names from the playlist groups database."""
    path = tv_groups_path(root)
    if not path.is_file():
        return [PARENT_US_SPORTS]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        groups = [str(g) for g in (data.get("groups") or []) if str(g).strip()]
        return groups or [PARENT_US_SPORTS]
    except Exception:  # noqa: BLE001
        return [PARENT_US_SPORTS]


def _norm_parent_label(label: str | None) -> str:
    """US SPORTS SECTION → US SPORTS for equality checks."""
    return re.sub(r"\s+SECTION$", "", (label or "").strip(), flags=re.I).upper()


def kind_for_route_feed(feed: str | None) -> str:
    """Shortcut kind stamped from route feed — never hardcode sports_linear."""
    f = (feed or "").strip().lower()
    if "news" in f:
        return "news_linear"
    if "max" in f:
        return "max_sports"
    if "entertain" in f:
        return "entertainment_linear"
    return "sports_linear"


def shortcut_meta_from_route(route: dict[str, Any]) -> dict[str, str]:
    """Parent group + kind for a confirmed section_route shortcut."""
    parent = str(route.get("parent") or "").strip() or PARENT_US_SPORTS
    return {
        "group": parent,
        "kind": kind_for_route_feed(str(route.get("feed") or "")),
        "parent": parent,
    }


def assert_parent_group(parent: str, root: Path | None = None) -> str:
    """Normalize to a known tv_groups parent (e.g. US SPORTS, not US SPORTS SECTION)."""
    groups = load_tv_groups(root)
    raw = parent.strip()
    if raw in groups:
        return raw
    stripped = re.sub(r"\s+SECTION$", "", raw, flags=re.I).strip()
    if stripped in groups:
        return stripped
    # Case-insensitive fallback
    low = {g.lower(): g for g in groups}
    if raw.lower() in low:
        return low[raw.lower()]
    if stripped.lower() in low:
        return low[stripped.lower()]
    return stripped or raw


def _append(row: dict[str, Any], root: Path | None = None) -> None:
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _espn_child_route(
    *,
    route_id: str,
    child: str,
    why: str,
    avoid_extra: list[str] | None = None,
) -> dict[str, Any]:
    """Parent US SPORTS → exact child row. No search fallback (siblings poison scoring)."""
    avoid = ["MAX SPORTS", "MAX-", "("] + list(avoid_extra or [])
    reject = list(REJECT_NATIONAL_LINEAR)
    if child == CHILD_US_ESPN:
        reject.extend(REJECT_ESPN_SIBLINGS)
    else:
        # ESPN2 child: still reject ESPNU / Deportes / etc., keep espn 2
        reject.extend(s for s in REJECT_ESPN_SIBLINGS if s not in ("espn 2", "espn2"))
    return {
        "id": route_id,
        "goal": "national_linear_espn",
        "feed": "national_linear",
        "parent": PARENT_US_SPORTS,  # tv_groups.json group id
        "child": child,
        "why": why,
        "atoms": [
            {"op": "ensure_guide"},
            # Do not tap left-nav "TV" here — it leaves All channels and hides US * parents.
            {"op": "tap_all_channels"},
            {
                "op": "open_section",
                "section": PARENT_US_SPORTS,  # parent — not "US SPORTS SECTION"
                "optional": False,
            },
            {
                "op": "open_row",
                "match": child,
                "prefer": [child],
                "reject": reject,
                "avoid_substr": avoid,
            },
            {"op": "keyevent_open"},
        ],
        # Tiny-preview / section_grid is NOT success — must punch to player.
        "accept_place": ["player", "player_or_blank", "player_chrome", "player_fullscreen"],
        "reject_groups": ["MAX SPORTS", "ESPN+ SECTION", "ESPN UNLIMITED"],
    }


def _default_routes() -> dict[str, Any]:
    """Human-shaped recipes. Atoms only — no remembered x,y."""
    return {
        "updated_utc": _now(),
        "policy": {
            "learn": (
                "One atom per step. Fresh dump before every tap. "
                "Parents = tv_groups sections (US SPORTS); children = rows under that "
                "parent (US: ESPN). Open parent, then child. Search is for event cards only. "
                "Log place_before → atom → place_after + frame for the open model."
            ),
            "reject_national_linear": list(REJECT_NATIONAL_LINEAR),
            "parents_from": "indexes/streamers_tv_groups.json",
        },
        "routes": {
            "ESPN_US": _espn_child_route(
                route_id="ESPN_US",
                child=CHILD_US_ESPN,
                why="Parent US SPORTS → child US: ESPN (national linear). Not ESPNU / MAX.",
                avoid_extra=["ESPNU", "ESPN U", "ESPN 2", "ESPN2", "DEPORTES", "ESPNEWS"],
            ),
            "ESPN2_US": _espn_child_route(
                route_id="ESPN2_US",
                child=CHILD_US_ESPN2,
                why="Parent US SPORTS → child US: ESPN 2 (Manningcast / ESPN2 linear).",
                avoid_extra=["ESPNU", "ESPN U", "DEPORTES", "ESPNEWS"],
            ),
            "TNT_US": {
                "id": "TNT_US",
                "goal": "national_linear_tnt",
                "feed": "national_linear",
                "parent": PARENT_US_ENTERTAINMENT,
                "child": CHILD_US_TNT,
                "why": (
                    "Parent US ENTERTAINMENT → child US: TNT (NHL on TNT / national). "
                    "Not US SPORTS; not LAT: TNT under ABC SECTION."
                ),
                "atoms": [
                    # Back out of DMA EPG; do NOT require US SPORTS (TNT ≠ sports rail).
                    {"op": "ensure_guide", "need_us_sports": False},
                    {"op": "tap_all_channels"},
                    {
                        "op": "open_section",
                        "section": PARENT_US_ENTERTAINMENT,
                        "optional": False,
                    },
                    {
                        "op": "open_row",
                        "match": CHILD_US_TNT,
                        "prefer": [CHILD_US_TNT, "TNT"],
                        "reject": ["LAT: TNT", "TNT SERIES", "TNT SPORTS", "MAX SPORTS"],
                        "avoid_substr": ["LAT:", "SERIES", "SPORTS 2", "("],
                        "require_sports_parent": False,
                    },
                    {"op": "keyevent_open"},
                ],
                "accept_place": ["player", "player_or_blank", "player_chrome", "player_fullscreen"],
                "reject_groups": ["US SPORTS", "US ABC SECTION", "MAX SPORTS"],
            },
            "FOX_NEWS_US": {
                "id": "FOX_NEWS_US",
                "goal": "national_linear_fox_news",
                "feed": "national_news",
                "parent": PARENT_US_NEWS,
                "child": CHILD_US_FOX_NEWS,
                "why": (
                    "Parent US NEWS → child US: FOX NEWS. "
                    "Not LAT: FOX NEWS under US ABC SECTION; not FOX Sports; "
                    "never scroll the rail to US SPORTS / US FOX SECTION."
                ),
                "atoms": [
                    {
                        "op": "ensure_guide",
                        "need_us_sports": False,
                        "need_section": PARENT_US_NEWS,
                    },
                    {
                        "op": "tap_all_channels",
                        "need_us_sports": False,
                        "need_section": PARENT_US_NEWS,
                    },
                    {
                        "op": "open_section",
                        "section": PARENT_US_NEWS,
                        "optional": False,
                    },
                    {
                        "op": "open_row",
                        "match": CHILD_US_FOX_NEWS,
                        "prefer": [CHILD_US_FOX_NEWS, "FOX NEWS"],
                        "reject": [
                            "LAT: FOX NEWS",
                            "FOX SPORTS",
                            "FOX SOCCER",
                            "FOX LOCALS",
                            "FOX WEATHER",
                            "FOX BUSINESS",
                            "LIVE NOW FOX",
                        ],
                        "avoid_substr": [
                            "LAT:",
                            "SPORTS",
                            "SOCCER",
                            "WEATHER",
                            "BUSINESS",
                            "(",
                        ],
                        "require_sports_parent": False,
                    },
                    {"op": "keyevent_open"},
                ],
                "accept_place": ["player", "player_or_blank", "player_chrome", "player_fullscreen"],
                "reject_groups": [
                    "US SPORTS",
                    "US ABC SECTION",
                    "US FOX SECTION",
                    "US ENTERTAINMENT",
                ],
            },
            "CNN_US": {
                "id": "CNN_US",
                "goal": "national_linear_cnn",
                "feed": "national_news",
                "parent": PARENT_US_NEWS,
                "child": CHILD_US_CNN,
                "why": (
                    "Parent US NEWS → child US: CNN. "
                    "Not LAT: CNN ESPANOL / INTERNATIONAL under US ABC SECTION. "
                    "Never scroll the rail to US SPORTS."
                ),
                "atoms": [
                    {
                        "op": "ensure_guide",
                        "need_us_sports": False,
                        "need_section": PARENT_US_NEWS,
                    },
                    {
                        "op": "tap_all_channels",
                        "need_us_sports": False,
                        "need_section": PARENT_US_NEWS,
                    },
                    {
                        "op": "open_section",
                        "section": PARENT_US_NEWS,
                        "optional": False,
                    },
                    {
                        "op": "open_row",
                        "match": CHILD_US_CNN,
                        "prefer": [CHILD_US_CNN, "CNN"],
                        "reject": [
                            "LAT: CNN",
                            "CNN ESPANOL",
                            "CNN INTERNATIONAL",
                            "HLN",
                        ],
                        "avoid_substr": ["LAT:", "ESPANOL", "INTERNATIONAL", "("],
                        "require_sports_parent": False,
                    },
                    {"op": "keyevent_open"},
                ],
                "accept_place": ["player", "player_or_blank", "player_chrome", "player_fullscreen"],
                "reject_groups": ["US SPORTS", "US ABC SECTION", "US ENTERTAINMENT"],
            },
            "ESPN_MAX_BAD": {
                "id": "ESPN_MAX_BAD",
                "goal": "do_not_use_for_national_ads",
                "feed": "max_sports",
                "deprecated": True,
                "why": "Wrong feed for national commercial corpus — keep as negative example",
                "atoms": [],
                "reject": True,
            },
            **{
                rid: _local_flagship_route(
                    route_id=rid,
                    section=section,
                    network=net,
                    prefer=prefer,
                )
                for rid, section, net, prefer in (
                    (
                        "CBS_LOCAL_FLAGSHIP",
                        "US CBS SECTION",
                        "CBS",
                        ["WCBS", "NEW YORK", "CBS"],
                    ),
                    (
                        "ABC_LOCAL_FLAGSHIP",
                        "US ABC SECTION",
                        "ABC",
                        ["WABC", "NEW YORK", "ABC"],
                    ),
                    (
                        "NBC_LOCAL_FLAGSHIP",
                        "US NBC SECTION",
                        "NBC",
                        ["WNBC", "NEW YORK", "NBC"],
                    ),
                    (
                        "FOX_LOCAL_FLAGSHIP",
                        "US FOX SECTION",
                        "FOX",
                        ["WNYW", "NEW YORK", "FOX"],
                    ),
                )
            },
        },
    }


def _local_flagship_route(
    *,
    route_id: str,
    section: str,
    network: str,
    prefer: list[str],
) -> dict[str, Any]:
    """Same recipe as CNN/Fox: guide → section → row → open. No call-sign search."""
    return {
        "id": route_id,
        "goal": f"local_flagship_{network.lower()}",
        "feed": "local_flagship",
        "parent": section,
        "child": prefer[0],
        "why": (
            f"Parent {section} → flagship row ({', '.join(prefer)}). "
            "Same atom path as CNN/Fox News. Never call-sign search."
        ),
        "atoms": [
            {
                "op": "ensure_guide",
                "need_us_sports": False,
                "need_section": section,
            },
            {
                "op": "tap_all_channels",
                "need_us_sports": False,
                "need_section": section,
            },
            {
                "op": "open_section",
                "section": section,
                "optional": False,
            },
            {
                "op": "open_row",
                "match": network,
                "prefer": prefer,
                "reject": [
                    f"{network} SPORTS",
                    "SPORTS",
                    "MAX SPORTS",
                    "PLUTO",
                    section,
                    f"US {network}",
                    f"US {network} SECTION",
                ],
                "avoid_substr": ["SPORTS", "MAX", "PLUTO", "(", " SECTION"],
                "require_sports_parent": False,
            },
            {"op": "keyevent_open"},
        ],
        "accept_place": [
            "player",
            "player_or_blank",
            "player_chrome",
            "player_fullscreen",
            "section_grid",
        ],
        "reject_groups": ["US SPORTS", "US NEWS", "US ENTERTAINMENT"],
    }


def load_routes(root: Path | None = None) -> dict[str, Any]:
    path = routes_path(root)
    if not path.is_file():
        data = _default_routes()
        save_routes(data, root)
        return data
    data = json.loads(path.read_text(encoding="utf-8"))
    defaults_full = _default_routes()
    defaults = defaults_full["routes"]
    data.setdefault("routes", {})
    # Parent→child recipes: always refresh from code (setdefaults left ESPNU /
    # Sports-scroll-on-news bugs frozen in indexes/streamers_nav_routes.json).
    for k in (
        "ESPN_US",
        "ESPN2_US",
        "FOX_NEWS_US",
        "CNN_US",
        "TNT_US",
        "CBS_LOCAL_FLAGSHIP",
        "ABC_LOCAL_FLAGSHIP",
        "NBC_LOCAL_FLAGSHIP",
        "FOX_LOCAL_FLAGSHIP",
    ):
        if k in defaults:
            data["routes"][k] = defaults[k]
    for k, v in defaults.items():
        data["routes"].setdefault(k, v)
    data["policy"] = defaults_full["policy"]
    return data


def save_routes(data: dict[str, Any], root: Path | None = None) -> Path:
    path = routes_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(data)
    data["updated_utc"] = _now()
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Place classifier (cheap, text-first — learning signal for vision later)
# ---------------------------------------------------------------------------


def _sectionish_labels(texts: list[str]) -> list[str]:
    out = []
    for t in texts:
        # Bare parents from tv_groups (US SPORTS) plus * SECTION headers
        if t in (
            "US SPORTS",
            "US ENTERTAINMENT",
            "US DOCUMENTARY",
            "US MOVIES",
            "US NEWS",
            "US KIDS",
            "NFL TEAMS/CHANNELS",
            "NFL A",
            "NFL Y",
            "NFL T",
        ):
            out.append(t)
            continue
        if t.endswith("SECTION") or "SECTION" in t.upper():
            out.append(t)
        elif re.fullmatch(r"-{3,}.+-{3,}", t.strip()):
            out.append(t)  # -------MAX SPORTS------- style
        elif t.upper() in {"MAX SPORTS", "AMAZON SPORTS", "NFL A", "NFL T", "US SPORTS"}:
            out.append(t)
    return out


def classify_place(
    texts: list[str],
    *,
    activity: str = "",
    dump_ok: bool | None = None,
    dump_reason: str | None = None,
) -> dict[str, Any]:
    """Return place id + evidence for the model."""
    from .ui_dump import DUMP_FAILED_MARKER

    low = " | ".join(t.lower() for t in texts)
    sections = _sectionish_labels(texts)
    evidence: list[str] = []

    # Tagged soft-fail / circuit — never alias as fullscreen player.
    if dump_ok is False or any(DUMP_FAILED_MARKER in str(t) for t in texts):
        return {
            "place": "dump_dead",
            "evidence": ["dump_failed", dump_reason or "ui_dump"],
            "sections": [],
            "dump_ok": False,
            "dump_reason": dump_reason or "dump_failed",
            "lesson": (
                "uiautomator dump dead (null-root/empty) — do not swipe-hunt; "
                "heal ADB / wait circuit; use frame_watch if picture needed."
            ),
        }

    if not texts:
        return {
            "place": "player_or_blank",
            "evidence": ["empty_dump"],
            "sections": [],
            "lesson": "Empty accessibility tree — usually fullscreen player or loading. Back once, re-dump.",
        }
    if any("popular games" in t.lower() or "search for games" in t.lower() for t in texts):
        return {"place": "bluestacks_home", "evidence": ["popular_games"], "sections": []}
    if "username" in low and "password" in low:
        return {"place": "login", "evidence": ["credentials"], "sections": []}
    if "add playlist" in low and "username" not in low:
        return {"place": "streamers_welcome", "evidence": ["add_playlist"], "sections": []}
    if any("fhd" in t.lower() or "stereo" in t.lower() for t in texts) and any(
        "fps" in t.lower() or re.fullmatch(r"\d{3,5}", t) for t in texts
    ):
        return {"place": "player", "evidence": ["player_chrome"], "sections": sections}
    # Player OSD without FHD/fps (common): Channels list + Stereo/0 ms/Multiview,
    # no All channels rail. Top-left parent badge alone is NOT guide_rail.
    joined = " | ".join(t.lower() for t in texts)
    if (
        ("channels list" in joined or "multiview" in joined)
        and ("stereo" in joined or "0 ms" in joined)
        and "all channels" not in joined
        and not any(re.fullmatch(r"-{3,}.+-{3,}", t.strip()) for t in texts)
    ):
        return {"place": "player", "evidence": ["player_osd"], "sections": sections}
    # Search overlay — require real Search chrome. Do NOT treat left-nav
    # "Search"/"Movies" alone as search_ui. Prefer guide when dashed section
    # headers or All channels are present (dump can ghost Search history).
    group_hdr = any(re.fullmatch(r"-{3,}.+-{3,}", t.strip()) for t in texts)
    # Guide anchors only — NOT bare "US: …" rows (Search results show those too).
    guide_anchor = group_hdr or "all channels" in low or "favorites" in low
    search_tabs = "channels" in low and "programs" in low and "movies" in low
    if ("search history" in low or search_tabs) and not guide_anchor:
        return {"place": "search_ui", "evidence": ["search_tabs"], "sections": sections}

    channelish = sum(
        1
        for t in texts
        if " | " in t or t.startswith("(") or re.match(r"^(AMZN|FLSP|NFL)\b", t, re.I)
    )
    if channelish >= 2 or group_hdr or "max sports" in low:
        evidence.append(f"channel_rows~{channelish}")
        if "max sports" in low:
            evidence.append("group=MAX_SPORTS")
        return {"place": "section_grid", "evidence": evidence, "sections": sections[:8]}

    if sections and ("all channels" in low or "favorites" in low or any(t.startswith("US ") for t in texts)):
        evidence.append(f"sections={sections[:6]}")
        return {"place": "guide_rail", "evidence": evidence, "sections": sections}
    if "favorites" in low or "all channels" in low:
        return {"place": "guide_rail", "evidence": ["favorites_or_all"], "sections": sections}
    if sections:
        return {"place": "section_grid", "evidence": ["section_header"], "sections": sections}
    return {"place": "unknown", "evidence": ["no_match"], "sections": sections}


def row_allowed(title: str, *, reject: list[str] | None = None) -> bool:
    low = title.lower()
    # None keeps the national-linear ban (Amazon/Max packs are not ESPN).
    # An explicit list, including empty, is the caller's rule.
    banned = REJECT_NATIONAL_LINEAR if reject is None else reject
    for frag in banned:
        if frag.lower() in low:
            return False
    return True


def _norm_espn(s: str) -> str:
    """``ESPN2`` and ``US: ESPN 2`` share one spelling."""
    return re.sub(r"\s+", " ", s.lower().replace("espn2", "espn 2")).strip()


def _asks_espn2(match: str, prefer: list[str] | None) -> bool:
    keys = [_norm_espn(match), *(_norm_espn(p) for p in (prefer or []))]
    return any(re.search(r"(^| )espn 2($| )", key) for key in keys)


def _is_espn2_row(title: str) -> bool:
    key = _norm_espn(title)
    if any(bad in key for bad in ("deportes", "espn u", "espnu", "espnews", "espn news", "ocho")):
        return False
    return re.search(r"(^| )espn 2($| )", key) is not None


def score_row(
    title: str,
    *,
    match: str,
    prefer: list[str] | None = None,
    reject: list[str] | None = None,
    avoid_substr: list[str] | None = None,
) -> int:
    """Score a channel *child* row. Prefer exact titles under the parent section.

    ``US: ESPN`` and ``ESPNU`` both contain \"ESPN\" — only the preferred child
    (and not rejected siblings) should win for national linear.
    """
    tstrip = title.strip()
    tupper = tstrip.upper()
    m = match.strip()
    mlow = m.lower()
    # Normalize ESPN2 spacing so ``US: ESPN2`` matches ``US: ESPN 2``.
    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s.lower().replace("espn2", "espn 2")).strip()

    # Parent rail chrome is never a child (``US CBS SECTION`` contains ``CBS``).
    if (
        tupper.endswith(" SECTION")
        or tupper.startswith("-------")
        or tupper
        in {
            "US CBS",
            "US ABC",
            "US NBC",
            "US FOX",
            "US NEWS",
            "US SPORTS",
            "US ENTERTAINMENT",
            "US MOVIES",
            "US KIDS",
            "US DOCUMENTARY",
        }
    ):
        return -10_000

    # Exact preferred child wins before avoid/reject substring traps
    # (e.g. never let sibling rules shadow ``US: ESPN``).
    if tstrip == m or tupper == m.upper() or _norm(tstrip) == _norm(m):
        return 400
    if not row_allowed(title, reject=reject):
        return -10_000
    low = title.lower()
    for frag in avoid_substr or []:
        if frag.lower() in low:
            return -10_000
    if mlow not in low and _norm(m) not in _norm(title):
        tokens = [
            w
            for w in re.findall(r"[a-z0-9]+", mlow)
            if len(w) > 3
        ]
        hits = [w for w in tokens if w in low]
        if tupper.startswith("AMZN") and len(hits) >= 2:
            return 70
        return -100
    # Prefer list: exact child first
    for p in prefer or []:
        if tstrip == p or tupper == p.upper():
            return 380
    score = 50
    # Bare network labels (no US: prefix) — weaker than US: children
    if tupper in {"ESPN", "ESPN USA"}:
        score += 60
    elif tupper in {"ESPN2", "ESPN 2"}:
        score += 40
    # DMA local rows (``NY | New York | CBS WCBS``) beat bare network match.
    if "|" in tstrip and any(
        tok in tupper for tok in ("CBS", "ABC", "NBC", "FOX", "CW")
    ):
        score += 80
    # ESPNU / Deportes / ESPN News are not the ESPN row. The guide writes
    # ESPN2 as ``US: ESPN 2``. That space used to match the sibling fragment
    # ``espn 2`` and throw the row out, because prefer is the letters ``espn2``.
    siblings = REJECT_ESPN_SIBLINGS
    if _asks_espn2(m, prefer) and _is_espn2_row(tstrip):
        siblings = tuple(s for s in siblings if s not in ("espn 2", "espn2"))
        score += 120
    prefer_low = {_norm(p) for p in (prefer or [])}
    if any(sib in low for sib in siblings):
        named = any(p in _norm(title) for p in prefer_low if p)
        # ``US: ESPN`` is a prefix of ``US: ESPN 2``. That prefix is not a request for ESPN2.
        espn2_prefix = "espn 2" in _norm(title) and not _asks_espn2(m, prefer)
        if not named or espn2_prefix:
            return -10_000
    if tstrip.startswith("("):
        score -= 40  # group-prefixed packs often wrong feed
    for p in prefer or []:
        if p.lower() in low and tstrip != p:
            score += 20
    if "max sports" in low:
        score -= 200
    return score


# ---------------------------------------------------------------------------
# Observation + atoms
# ---------------------------------------------------------------------------


def _screencap(instance: dict[str, Any], dest: Path) -> str | None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    remote = "/sdcard/ohush_nav.png"
    rc, _ = adb(instance, ["shell", "screencap", "-p", remote], timeout=20)
    if rc != 0:
        return None
    rc, _ = adb(instance, ["pull", remote, str(dest)], timeout=20)
    adb(instance, ["shell", "rm", remote], timeout=10)
    return str(dest) if dest.is_file() and rc == 0 else None


def _dump_ui_soft(
    instance: dict[str, Any],
    dest: Path,
    *,
    tries: int = 3,
    caller: str = "streamers_nav",
) -> ET.Element:
    """Soft dump via ui_dump contract — tagged DUMP_FAILED on exhaust, never silent empty."""
    from .ui_dump import dump_ui_soft

    return dump_ui_soft(instance, dest, tries=tries, caller=caller)


def observe(
    instance: dict[str, Any],
    *,
    root: Path,
    traj_id: str,
    step: int,
    tag: str,
) -> dict[str, Any]:
    """Fresh dump + still + place — the learning observation."""
    from .ui_dump import dump_meta_from_ui, is_dump_failed_ui

    probe = root / "work" / "streamers_nav" / traj_id
    probe.mkdir(parents=True, exist_ok=True)
    xml_path = probe / f"{step:02d}_{tag}.xml"
    png_path = probe / f"{step:02d}_{tag}.png"
    ui = _dump_ui_soft(instance, xml_path, caller=f"observe:{tag}")
    texts = _texts(ui)
    meta = dump_meta_from_ui(ui)
    dump_ok = bool(meta.get("dump_ok")) and not is_dump_failed_ui(ui, texts)
    frame = _screencap(instance, png_path)
    place = classify_place(
        texts,
        dump_ok=dump_ok,
        dump_reason=str(meta.get("dump_reason") or "") or None,
    )
    return {
        "ui": ui,
        "texts": texts,
        "texts_head": texts[:40],
        "xml": str(xml_path),
        "frame": frame,
        "place": place["place"],
        "place_meta": place,
        "dump_ok": dump_ok,
        "dump_reason": meta.get("dump_reason"),
        "dump_fabricated": bool(meta.get("dump_fabricated")),
    }


def _ensure_instance(instance_id: str, root: Path) -> dict[str, Any]:
    instance = get_instance(instance_id, root)
    launch_bluestacks(instance, launch_app=True)
    connect_adb(instance)
    if not wait_for_adb(instance, seconds=60):
        raise RuntimeError("ADB not ready")
    return instance


def atom_back(instance: dict[str, Any]) -> dict[str, Any]:
    adb(instance, ["shell", "input", "keyevent", "4"])
    time.sleep(0.8)
    return {"ok": True, "op": "back", "lesson": "Back (keyevent 4) leaves player/search one level; do not spam or you exit Streamers."}


def _selected_channel_tap(ui: ET.Element | None) -> tuple[str, tuple[int, int]] | None:
    """Center of the highlighted station row already on the guide.

    Streamers marks the row ``selected``. The label looks like
    ``CA | Los Angeles | ABC KABC``, which is not the shortcut alias
    ``LAT: ABC``. Double-tap that row. Do not search another city.
    """
    if ui is None:
        return None
    for node in ui.iter("node"):
        if node.attrib.get("selected") != "true":
            continue
        text = (node.attrib.get("text") or "").strip()
        if " | " not in text:
            continue
        m = re.fullmatch(
            r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds") or ""
        )
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if y1 < 120:
            continue
        return text, ((x1 + x2) // 2, (y1 + y2) // 2)
    return None


def _channel_tap_xy(ui: ET.Element | None, label: str) -> tuple[int, int] | None:
    """Center of ``label`` row. Prefer tiles below the search field (y≥120).

    Search results often show the query string again in the EditText (~y=69–110);
    tapping that never opens the channel.
    """
    if ui is None or not label:
        return None
    hits: list[tuple[int, int, int]] = []  # y1, cx, cy
    for node in ui.iter("node"):
        text = (node.attrib.get("text") or "").strip()
        if text != label:
            continue
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds") or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        hits.append((y1, (x1 + x2) // 2, (y1 + y2) // 2))
    if not hits:
        return None
    below = [h for h in hits if h[0] >= 120]
    y1, cx, cy = (below or hits)[-1]
    return (cx, cy)


def atom_double_open_channel(
    instance: dict[str, Any],
    obs: dict[str, Any] | None = None,
    *,
    match: str | None = None,
    fallback_xy: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Owner-taught: double-tap the channel row → fullscreen from tiny-preview guide.

    Not long-Back. Not d-pad only. Same channel label, two taps.
    """
    obs = obs or {}
    ui = obs.get("ui")
    texts = list(obs.get("texts") or obs.get("texts_head") or [])
    label = match
    if not label:
        # Prefer an already-highlighted US:/LAT: row on-screen.
        for t in texts:
            if t.startswith("US:") or t.startswith("LAT:"):
                label = t
                break
    xy = _channel_tap_xy(ui, str(label or ""))
    if xy is None and label:
        # Fresh dump if obs was stale.
        try:
            from .ui_dump import dump_ui_soft

            probe = ensure_data_layout() / "work" / "streamers_nav" / "double_open"
            probe.mkdir(parents=True, exist_ok=True)
            ui = dump_ui_soft(instance, probe / "pre.xml", caller="double_open")
            texts = _texts(ui)
            xy = _channel_tap_xy(ui, str(label))
        except Exception:
            xy = None
    if xy is None:
        selected = _selected_channel_tap(ui)
        if selected:
            label, xy = selected
    via = "dump"
    if xy is None and fallback_xy is not None:
        # The row was just tapped. An empty dump does not mean it moved.
        try:
            xy = (int(fallback_xy[0]), int(fallback_xy[1]))
            via = "saved_row"
        except (TypeError, ValueError, IndexError):
            xy = None
    if xy is None:
        # No row to tap. Do not send d-pad center: that hits a fullscreen
        # player when the dump was empty, and it does not leave the guide.
        return {
            "ok": False,
            "op": "double_open_channel",
            "match": label,
            "error": "double_tap_target_missing",
            "lesson": "No highlighted station row. Do not center-key and do not search.",
        }
    x, y = xy
    adb(instance, ["shell", "input", "tap", str(x), str(y)])
    time.sleep(0.18)
    adb(instance, ["shell", "input", "tap", str(x), str(y)])
    time.sleep(1.5)
    return {
        "ok": True,
        "op": "double_open_channel",
        "match": label,
        "xy": [x, y],
        "via": via,
        "fullscreen_punch": True,
        "lesson": (
            "Double-tap the same channel row to leave tiny-preview guide for fullscreen. "
            "Owner-taught; prefer over long-Back rematchimize."
        ),
    }


def atom_rematchimize(
    instance: dict[str, Any],
    *,
    match: str | None = None,
) -> dict[str, Any]:
    """Fullscreen from guide preview — double-tap focused channel (owner-taught).

    Long-press Back is fallback only.
    """
    try:
        root = ensure_data_layout()
        probe = root / "work" / "streamers_nav" / "rematchimize"
        probe.mkdir(parents=True, exist_ok=True)
        from .ui_dump import dump_ui_soft

        ui = dump_ui_soft(instance, probe / "pre.xml", caller="rematchimize")
        texts = _texts(ui)
        label = match or next(
            (t for t in texts if t.startswith("US:") or t.startswith("LAT:")), None
        )
        out = atom_double_open_channel(
            instance, {"ui": ui, "texts": texts}, match=label
        )
        if out.get("xy"):
            return {**out, "op": "rematchimize", "ok": True}
    except Exception:
        pass
    from .streamers_recover import rematchimize_longpress_enabled

    if not rematchimize_longpress_enabled():
        # One more fresh double-tap before giving up — gated long-Back used to
        # leave FOX/CNN sitting on guide_rail all morning after reboot.
        try:
            retry = atom_double_open_channel(instance, match=match)
            if retry.get("xy"):
                time.sleep(1.2)
                return {
                    **retry,
                    "op": "rematchimize",
                    "ok": True,
                    "fallback": "double_tap_retry",
                    "lesson": (
                        "Double-tap retry after first miss (Hold-Back rematchimize gated). "
                        "Prefer landing fullscreen without long-Back."
                    ),
                }
        except Exception:
            pass
        return {
            "ok": False,
            "op": "rematchimize",
            "fallback": "longpress_back_skipped",
            "match": match,
            "lesson": (
                "Double-tap channel failed — Hold-Back rematchimize gated off "
                "(OHUSH_REMATCHIMIZE_LONGPRESS=0). Prefer double-tap same channel row."
            ),
        }
    adb(instance, ["shell", "input", "keyevent", "--longpress", "4"])
    time.sleep(1.6)
    return {
        "ok": True,
        "op": "rematchimize",
        "fallback": "longpress_back",
        "match": match,
        "lesson": (
            "Double-tap channel failed — long-press Back rematchimizes preview. "
            "Prefer double-tap same channel row."
        ),
    }


def atom_keyevent_open(
    instance: dict[str, Any],
    obs: dict[str, Any] | None = None,
    *,
    match: str | None = None,
) -> dict[str, Any]:
    """Open selected row — double-tap channel when we know the label; else d-pad center."""
    # Kept name for route recipes; behavior is owner-taught double-tap first.
    return atom_double_open_channel(instance, obs, match=match)


def _guide_rail_chrome(texts: list[str]) -> bool:
    """True when All/Favorites/US* chrome is visible (rail alive — not yet US SPORTS)."""
    if "Search history" in texts:
        return False
    if "All channels" in texts or "Favorites" in texts:
        return True
    genre = ("US SPORTS", "US ENTERTAINMENT", "US NEWS", "US MOVIES", "US KIDS")
    if sum(1 for p in genre if p in texts) >= 2:
        return True
    # Genre parents only — never treat DMA packs (US FOX SECTION) as rail chrome.
    if any(
        t.startswith("US ")
        and "SECTION" not in t.upper()
        and len(t) < 28
        for t in texts
    ):
        return True
    return False


def _inside_section_channel_list(texts: list[str]) -> bool:
    """True when deep in one section's channel/EPG rows (not the genre parent rail).

    Example: US SPORTS open on VSIN/WILLOW rows — ``US SPORTS`` alone is chrome-ish
    but US NEWS / All channels are gone; Back is required before rail scroll.
    Also true when the left rail shows many genre parents but the *grid* is still
    deep sports channel rows (News label visible ≠ News section open).
    """
    us_colon = sum(1 for t in texts if str(t).startswith("US:"))
    genres = ("US SPORTS", "US ENTERTAINMENT", "US NEWS", "US MOVIES", "US KIDS")
    genre_hits = sum(1 for g in genres if g in texts)
    numbered = sum(1 for t in texts if re.fullmatch(r"\d{2,4}", str(t).strip()))
    # End-of-alphabet sports rows — strong signal we are inside Sports grid.
    deep_sports = sum(
        1
        for t in texts
        if str(t).upper().startswith("US:")
        and any(
            frag in str(t).upper()
            for frag in (
                "VSIN",
                "WILLOW",
                "WWE",
                "YES NETWORK",
                "WORLD POKER",
                "WOMENS SPORTS",
                "WORLD OF FREESPORTS",
            )
        )
    )
    if deep_sports >= 2 and us_colon >= 3:
        return True
    if "All channels" in texts or "Favorites" in texts:
        # Favorites/All chrome with deep sports rows still needs Back/scroll.
        return deep_sports >= 2 and us_colon >= 3
    if us_colon >= 3 and genre_hits <= 1:
        return True
    if numbered >= 3 and genre_hits <= 1 and us_colon >= 1:
        return True
    return False


def _section_labels(section: str | None) -> set[str]:
    """Accept both ``US CBS`` and ``US CBS SECTION`` (Streamers rail uses the latter)."""
    raw = (section or "").strip().upper()
    if not raw:
        return set()
    base = re.sub(r"\s+SECTION$", "", raw, flags=re.I).upper()
    labels = {base, raw, f"{base} SECTION"}
    return {x for x in labels if x}


def _section_label_visible(texts: list[str], section: str | None) -> bool:
    """True when the left rail shows the parent (with or without `` SECTION``)."""
    want = _section_labels(section)
    if not want:
        return False
    have = {str(t).strip().upper() for t in texts if str(t).strip()}
    return bool(want & have)


def _guide_rail_ready(
    texts: list[str],
    *,
    need_us_sports: bool = False,
    need_section: str | None = None,
) -> bool:
    """True when the left rail can reach the route's parent (not Search / lone DMA).

    ESPN: ``need_us_sports=True``. News: ``need_section='US NEWS'``.
    Locals: ``need_section='US CBS SECTION'`` — rail text is ``US CBS SECTION``,
    never the stripped ``US CBS`` alone.
    Deep inside one section's channel/EPG rows is never ready — Back first.
    """
    if "Search history" in texts:
        return False
    if _inside_section_channel_list(texts):
        return False
    want = re.sub(r"\s+SECTION$", "", (need_section or "").strip(), flags=re.I).upper()
    if want:
        if _section_label_visible(texts, want):
            return True
        if _section_open_confirmed(texts, want):
            return True
        return False
    if need_us_sports:
        return "US SPORTS" in texts
    return _guide_rail_chrome(texts)


def _dump_texts_empty(texts: list[str] | None) -> bool:
    """Soft/null dumps yield no usable labels — hunting on them cascades Bug 2."""
    if not texts:
        return True
    useful = [t for t in texts if str(t).strip()]
    return len(useful) == 0


def atom_ensure_guide(
    instance: dict[str, Any],
    obs: dict[str, Any],
    root: Path,
    traj_id: str,
    step: int,
    *,
    need_us_sports: bool = True,
    need_section: str | None = None,
) -> dict[str, Any]:
    """Leave Search/player/EPG and land on the left genre rail.

    ESPN path: ``need_us_sports=True`` (US SPORTS required).
    News path: ``need_section='US NEWS'`` — do not demand Sports.
    TNT path: ``need_us_sports=False`` — All channels / US ENTERTAINMENT chrome is enough.
    """
    probe = root / "work" / "streamers_nav" / traj_id
    place = obs["place"]
    texts = list(obs.get("texts") or [])
    want_section = (
        re.sub(r"\s+SECTION$", "", (need_section or "").strip(), flags=re.I) or None
    )

    def _ready(t: list[str]) -> bool:
        return _guide_rail_ready(
            t, need_us_sports=need_us_sports, need_section=want_section
        )
    # Relaunch only from the real home screen. A fullscreen show has no UI
    # text; that empty dump is not the home screen and must not kill the app.
    on_home = place == "bluestacks_home" or any(
        "popular games" in t.lower() for t in texts
    )
    if on_home:
        adb(
            instance,
            ["shell", "monkey", "-p", "ar.tvplayer.tv", "-c", "android.intent.category.LAUNCHER", "1"],
        )
        time.sleep(3.5)
        actions = ["relaunch"]
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_relaunch.xml")
        texts = _texts(ui)
        place = classify_place(texts)["place"]

    actions: list[str] = []
    ui = obs["ui"]
    # Dismiss Search overlay — classify often calls this guide_rail while Search history is up.
    for i in range(4):
        texts = _texts(ui)
        if "Search history" in texts or (
            place in {"search_ui", "search_hub"} and not _guide_rail_chrome(texts)
        ):
            atom_back(instance)
            time.sleep(0.55)
            actions.append("back_search")
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_back_{i}.xml")
            place = classify_place(_texts(ui))["place"]
            continue
        break

    texts = _texts(ui)
    # Parent already on rail / open — do not scroll to a sibling (Sports ≠ News).
    if _ready(texts):
        ready_lesson = (
            f"Guide rail ready — {want_section} visible."
            if want_section
            else (
                "Guide rail ready — US SPORTS visible (not bare All / Entertainment)."
                if need_us_sports
                else "Guide rail ready — All/Entertainment chrome visible."
            )
        )
        return {
            "ok": True,
            "op": "ensure_guide",
            "via": "+".join(actions) or "already",
            "lesson": ready_lesson,
            "us_sports_visible": bool(need_us_sports and "US SPORTS" in texts),
            "need_section": want_section,
        }

    # Deep in one section's channel rows (e.g. US SPORTS → VSIN/WILLOW). Back until
    # the genre rail / All channels returns — rail-scroll alone cannot reach US NEWS.
    if _inside_section_channel_list(texts):
        for i in range(2):
            atom_back(instance)
            time.sleep(0.7)
            actions.append("back_section_channels")
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_back_sec_{i}.xml")
            texts = _texts(ui)
            place = classify_place(texts)["place"]
            if _ready(texts):
                return {
                    "ok": True,
                    "op": "ensure_guide",
                    "via": "+".join(actions),
                    "lesson": (
                        f"Backed out of section channel list — {want_section or 'rail'} ready."
                    ),
                    "texts_head": texts[:20],
                    "need_section": want_section,
                    "us_sports_visible": bool(need_us_sports and "US SPORTS" in texts),
                }
            if (
                "All channels" in texts
                or "Favorites" in texts
                or not _inside_section_channel_list(texts)
            ):
                break

    # Stuck inside a DMA / pack EPG (US FOX SECTION, NFL A, …) without the
    # left-rail genre list — Back reveals US SPORTS / All channels.
    pack_or_dma = (
        any(
            t in texts
            for t in (
                "US FOX SECTION",
                "US CBS SECTION",
                "US NBC SECTION",
                "US ABC SECTION",
                "US CW/MY/PBS SECTION",
                "NFL A",
                "NFL Y",
                "NFL T",
                "NFL TEAMS/CHANNELS",
            )
        )
        and "US SPORTS" not in texts
        and "All channels" not in texts
    )
    if pack_or_dma or (
        place in {"section_grid", "guide_rail", "guide"} and not _guide_rail_chrome(texts)
    ):
        for i in range(2):
            atom_back(instance)
            time.sleep(0.7)
            actions.append("back_dma_epg")
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_back_dma_{i}.xml")
            texts = _texts(ui)
            place = classify_place(texts)["place"]
            if _ready(texts):
                return {
                    "ok": True,
                    "op": "ensure_guide",
                    "via": "+".join(actions),
                    "lesson": "Backed out of DMA/pack EPG — US SPORTS on rail.",
                    "texts_head": texts[:20],
                    "us_sports_visible": True,
                }
            if "US SPORTS" in texts or _guide_rail_chrome(texts):
                break
            # Too many Backs leave Streamers — relaunch once.
            if any("popular games" in t.lower() for t in texts):
                adb(
                    instance,
                    [
                        "shell",
                        "monkey",
                        "-p",
                        "ar.tvplayer.tv",
                        "-c",
                        "android.intent.category.LAUNCHER",
                        "1",
                    ],
                )
                time.sleep(3.2)
                actions.append("relaunch_after_home")
                ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_relaunch_home.xml")
                texts = _texts(ui)
                place = classify_place(texts)["place"]
                if _ready(texts):
                    return {
                        "ok": True,
                        "op": "ensure_guide",
                        "via": "+".join(actions),
                        "lesson": "Relaunched after Back hit BlueStacks home; US SPORTS on rail.",
                        "texts_head": texts[:20],
                        "us_sports_visible": True,
                    }
                break

    if "TV guide" in texts:
        _tap_text(instance, ui, "TV guide")
        time.sleep(1.6)
        actions.append("tv_guide")
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_tvguide.xml")
        texts = _texts(ui)
        if _ready(texts):
            return {
                "ok": True,
                "op": "ensure_guide",
                "via": "+".join(actions),
                "lesson": "US SPORTS on rail after TV guide.",
                "us_sports_visible": True,
            }

    # Only tap All channels when Sports is missing — retapping while already on
    # the rail often lands a huge hit-target and blanks the dump.
    if "All channels" in texts and not _ready(texts):
        _tap_text(instance, ui, "All channels")
        time.sleep(1.0)
        actions.append("all_channels")
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_allch.xml")
        texts = _texts(ui)

    if _ready(texts):
        return {
            "ok": True,
            "op": "ensure_guide",
            "via": "+".join(actions) or "already",
            "lesson": "Guide rail ready — US SPORTS visible (not bare All / Entertainment).",
            "us_sports_visible": True,
        }

    # player / blank / unknown — Back once, then require rail on next atoms
    if place in {"player", "player_or_blank", "unknown"} or not texts:
        atom_back(instance)
        time.sleep(0.6)
        actions.append(f"back_from_{place}")
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_ensure_back_player.xml")
        texts = _texts(ui)
        if "TV guide" in texts:
            _tap_text(instance, ui, "TV guide")
            time.sleep(1.4)
            actions.append("tv_guide")
            texts = _texts(_dump_ui_soft(instance, probe / f"{step:02d}_ensure_tvguide2.xml"))

    ready = _ready(texts)
    # Scroll to the parent this route needs (News / Sports / Entertainment).
    if not ready:
        try:
            want_label = (
                want_section
                if want_section
                else ("US SPORTS" if need_us_sports else "US ENTERTAINMENT")
            )
            scrolled = scroll_left_rail_for_label(
                instance,
                label=want_label,
                probe=probe,
                tag=f"{step:02d}_ensure_{want_label.replace(' ', '_').lower()}",
                max_swipes=4,
            )
            texts = list(scrolled.get("texts") or [])
            if scrolled.get("ok") or _ready(texts):
                ready = True
                actions.append(f"scroll_to_{want_label.replace(' ', '_').lower()}")
        except Exception:
            pass
    return {
        "ok": ready,
        "op": "ensure_guide",
        "via": "+".join(actions) or f"from_{place}",
        "us_sports_visible": bool(ready and need_us_sports),
        "need_us_sports": need_us_sports,
        "need_section": want_section,
        "error": None if ready else "guide_rail_not_ready",
        "texts_head": texts[:20],
        "lesson": (
            (
                f"Guide rail ready — {want_section} visible."
                if want_section
                else (
                    "Guide rail ready — US SPORTS visible."
                    if need_us_sports
                    else "Guide rail ready — All/Entertainment chrome visible."
                )
            )
            if ready
            else (
                f"Could not land {want_section} on the left rail. Recover before open_section."
                if want_section
                else (
                    "Could not land US SPORTS on the left rail (bare All / Entertainment / empty "
                    "does not count). Recover before open_section."
                    if need_us_sports
                    else "Could not leave DMA EPG to the genre rail for Entertainment/TNT."
                )
            )
        ),
    }


def atom_tap_left_nav(instance: dict[str, Any], obs: dict[str, Any], *, label: str) -> dict[str, Any]:
    texts = obs["texts"]
    if label not in texts:
        # Left chrome sometimes hidden on guide — still ok
        return {
            "ok": True,
            "op": "tap_left_nav",
            "label": label,
            "skipped": True,
            "lesson": f"Left nav '{label}' not in dump (chrome may be collapsed). Continue.",
        }
    tapped = _tap_text(instance, obs["ui"], label)
    time.sleep(1.0)
    return {
        "ok": bool(tapped),
        "op": "tap_left_nav",
        "label": label,
        "tap": tapped,
        "lesson": f"Human path starts at left nav '{label}' (TV / Search / …), not a random grid tap.",
    }


def atom_search_channels(
    instance: dict[str, Any],
    obs: dict[str, Any],
    *,
    query: str,
    match: str,
    prefer: list[str] | None = None,
    reject: list[str] | None = None,
    avoid_substr: list[str] | None = None,
    root: Path,
    traj_id: str,
    step: int,
) -> dict[str, Any]:
    """Search → Channels tab → pick allowed row. Used when section rail lacks US SPORTS."""
    from .streamers_open import (
        _clear_search_field,
        _type_search_query,
        _open_search_via_longpress,
    )

    probe = root / "work" / "streamers_nav" / traj_id
    ui = obs["ui"]
    texts = obs["texts"]
    if "Search" not in texts:
        # Peek left chrome (TV / Search) — often collapsed while grid-focused
        adb(instance, ["shell", "input", "tap", "40", "200"])
        time.sleep(0.6)
        ui = _dump_ui(instance, probe / f"{step:02d}_left_peek.xml")
        texts = _texts(ui)
    if "Search" in texts:
        _tap_text(instance, ui, "Search")
        time.sleep(0.9)
        ui = _dump_ui(instance, probe / f"{step:02d}_search.xml")
    else:
        opened = _open_search_via_longpress(instance, ui, probe)
        if not opened.get("ok"):
            # Last resort: long-press any EPG row text (even AMZN) only to open the menu
            parents = {c: p for p in ui.iter() for c in list(p)}
            pressed = False
            for node in ui.iter("node"):
                t = (node.attrib.get("text") or "").strip()
                b = node.attrib.get("bounds") or ""
                if not t or not b or len(t) < 4:
                    continue
                if not ( " | " in t or t.startswith("(") or t.startswith("NFL") or t.startswith("SN")):
                    continue
                m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", b)
                if not m:
                    continue
                x1, y1, x2, y2 = map(int, m.groups())
                if y1 < 380:
                    continue
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                adb(instance, ["shell", "input", "swipe", str(cx), str(cy), str(cx), str(cy), "2800"])
                time.sleep(1.5)
                menu = _dump_ui(instance, probe / f"{step:02d}_menu.xml")
                mt = _texts(menu)
                if "Search" in mt:
                    _tap_text(instance, menu, "Search")
                    time.sleep(0.8)
                    ui = _dump_ui(instance, probe / f"{step:02d}_search.xml")
                    pressed = True
                    break
            if not pressed:
                return {
                    "ok": False,
                    "op": "search_channels",
                    "error": "search_not_opened",
                    "detail": opened,
                    "lesson": "Could not open Search (no left Search + long-press failed). Need a visible EPG row to long-press.",
                }
        else:
            ui = opened["ui"]
    _clear_search_field(instance, ui)
    _type_search_query(instance, query)
    adb(instance, ["shell", "input", "keyevent", "66"])
    time.sleep(2.0)
    ui = _dump_ui(instance, probe / f"{step:02d}_results.xml")
    texts = _texts(ui)
    if "Channels" in texts:
        _tap_text(instance, ui, "Channels")
        time.sleep(1.0)
        ui = _dump_ui(instance, probe / f"{step:02d}_channels_tab.xml")
        texts = _texts(ui)
    scored = []
    rejected = []
    for t in texts:
        s = score_row(t, match=match, prefer=prefer, reject=reject, avoid_substr=avoid_substr)
        if match.lower() in t.lower() and s <= -10_000:
            rejected.append(t)
        elif s >= 10:
            scored.append((s, t))
    if not scored:
        return {
            "ok": False,
            "op": "search_channels",
            "query": query,
            "rejected_examples": rejected[:12],
            "titles_head": texts[:30],
            "lesson": (
                "Search ESPN only returned rejected packs (e.g. MAX SPORTS). "
                "That is the wrong feed for national commercials — do not open them. "
                "Need a bare ESPN / US linear row in the playlist."
            ),
            "chose": None,
        }
    score, title = max(scored, key=lambda x: x[0])
    tapped = _tap_text(instance, ui, title, contains=False) or _tap_text(instance, ui, title, contains=True)
    time.sleep(0.6)
    return {
        "ok": bool(tapped),
        "op": "search_channels",
        "query": query,
        "chosen": title,
        "score": score,
        "rejected_examples": rejected[:12],
        "tap": tapped,
        "lesson": (
            f"Search '{query}' → Channels tab → chose '{title}' (score={score}). "
            f"Rejected {len(rejected)} MAX/pack titles — model must learn that reject list."
        ),
    }


def _rail_has_us_sports(texts: list[str]) -> bool:
    """True only when the US SPORTS parent label is on the rail — not Entertainment/All."""
    return "US SPORTS" in texts


def _wrong_us_parent(texts: list[str]) -> str | None:
    """Selected / visible sibling parent that is NOT US SPORTS."""
    # Top-right section chrome often echoes the active group.
    for bad in (
        "US ENTERTAINMENT",
        "US NEWS",
        "US MOVIES",
        "US DOCUMENTARY",
        "US KIDS",
        "US MUSIC",
    ):
        if bad in texts and "US SPORTS" not in texts:
            return bad
    if "-------US ENTERTAINMENT-------" in " | ".join(texts).upper():
        return "US ENTERTAINMENT"
    return None


def _rail_chrome_visible(texts: list[str]) -> bool:
    return (
        "All channels" in texts
        or "Favorites" in texts
        or _rail_has_us_sports(texts)
        or any(t.startswith("US ") and t.endswith(("ENTERTAINMENT", "NEWS", "MOVIES", "SPORTS")) for t in texts)
    )


def _norm_parent(name: str) -> str:
    return re.sub(r"\s+SECTION$", "", re.sub(r"\s+", " ", name.strip()), flags=re.I).upper()


def rail_scroll_direction(visible: list[str], target: str, order: list[str]) -> str:
    """Which way the parent column should move.

    ``order`` is the rail from top to bottom, the list collected from the guide.
    A target above the names on screen scrolls up. A target below them scrolls
    down. ``here`` means those names already span the target. ``top`` means
    the rows on screen are not in that list, so the search starts over at the top.
    """
    if not order or not str(target or "").strip():
        return "top"
    index = {_norm_parent(name): i for i, name in enumerate(order)}
    want_i = index.get(_norm_parent(target))
    if want_i is None:
        return "top"
    spots = [index[_norm_parent(name)] for name in visible if _norm_parent(name) in index]
    if not spots:
        return "top"
    if want_i in spots:
        return "here"
    if want_i < min(spots):
        return "up"
    if want_i > max(spots):
        return "down"
    return "here"


def scroll_left_rail_for_label(
    instance: dict[str, Any],
    *,
    label: str,
    probe: Path,
    tag: str = "rail",
    max_swipes: int = 28,
) -> dict[str, Any]:
    """Scroll the left parent column until ``label`` is on screen.

    The column order is the collected parent list, top to bottom. Names above
    the rows on screen are reached by scrolling up. Names below them scroll
    down. A name that is not in that list is sought from the top. The swipe
    stays on the parent column (x 307). x 580 moves the channel grid.
    """
    probe.mkdir(parents=True, exist_ok=True)

    def _swipe_down(n: int = 1) -> None:
        for _ in range(n):
            adb(instance, ["shell", "input", "swipe", "307", "720", "307", "280", "240"])
            time.sleep(0.12)

    def _swipe_up(n: int = 1) -> None:
        for _ in range(n):
            adb(instance, ["shell", "input", "swipe", "307", "280", "307", "720", "240"])
            time.sleep(0.12)

    from .ui_dump import DUMP_FAILED_MARKER, circuit_is_open, dump_meta_from_ui, is_dump_failed_ui

    def _dump(name: str):
        return _dump_ui_soft(
            instance,
            probe / f"{tag}_{name}.xml",
            tries=1,
            caller=f"scroll_rail:{tag}:{name}",
        )

    def _dead(ui_el: ET.Element, texts_l: list[str]) -> bool:
        return is_dump_failed_ui(ui_el, texts_l) or (
            not texts_l and not dump_meta_from_ui(ui_el).get("dump_ok", True)
        )

    if circuit_is_open(instance):
        return {
            "ok": False,
            "ui": None,
            "texts": [],
            "swipes": 0,
            "via": "dump_circuit_open",
            "error": "ui_dump_circuit_open",
            "dump_ok": False,
            "head": [],
        }

    # Cheap peek — if dump is dead, abort (do not blind-swipe the rail).
    ui = _dump("peek")
    texts = _texts(ui)
    dead_streak = 0
    if _dead(ui, texts):
        return {
            "ok": False,
            "ui": ui,
            "texts": texts,
            "swipes": 0,
            "via": "dump_dead",
            "error": "dump_dead",
            "dump_ok": False,
            "dump_reason": dump_meta_from_ui(ui).get("dump_reason"),
            "head": texts[:24],
        }
    # Only treat as already-visible when the label sits in a tappable mid-rail band.
    # Top chrome chips (y≈40) share the same text and used to short-circuit FOX/CNN.
    _xy0 = _section_label_xy(ui, label)
    if label in texts and _xy0 is not None and _xy0[2] >= 100:
        return {"ok": True, "ui": ui, "texts": texts, "swipes": 0, "via": "already", "dump_ok": True}
    if label in texts and (_xy0 is None or _xy0[2] < 100):
        # Clipped under top chrome — pull into mid-rail before declaring success.
        ui = _center_rail_label(instance, ui, label, probe=probe, step=0)
        texts = _texts(ui)
        _xy0 = _section_label_xy(ui, label)
        if _xy0 is not None and _xy0[2] >= 100:
            return {
                "ok": True,
                "ui": ui,
                "texts": texts,
                "swipes": 0,
                "via": "centered_clip",
                "dump_ok": True,
            }
    from .guide_catalog import _rail_labels, load_groups

    def _parents(ui_el: ET.Element, texts_l: list[str]) -> list[str]:
        del texts_l
        return _rail_labels(ui_el)

    def _on_target(ui_el: ET.Element, texts_l: list[str]) -> bool:
        for candidate in (label, f"{label} SECTION"):
            if candidate not in texts_l:
                continue
            xy = _section_label_xy(ui_el, candidate)
            if xy is not None and xy[2] >= 100:
                return True
        return False

    order = load_groups()
    way = rail_scroll_direction(_parents(ui, texts), label, order)
    # Unknown rows: walk up to the top of the column, then down from there.
    from_top = way == "top"
    if way in {"top", "here"}:
        way = "up"
    total = 0
    stuck = 0
    flipped = False
    last_sig: tuple[str, ...] | None = None
    while total < max_swipes:
        if way == "up":
            _swipe_up(1)
        else:
            _swipe_down(1)
        total += 1
        ui = _dump(f"{way}_{total}")
        texts = _texts(ui)
        if _dead(ui, texts) or not texts:
            dead_streak += 1
            if dead_streak >= 2:
                return {
                    "ok": False,
                    "ui": ui,
                    "texts": texts,
                    "swipes": total,
                    "via": "dump_dead",
                    "error": "dump_dead_consecutive",
                    "dump_ok": False,
                    "dump_reason": dump_meta_from_ui(ui).get("dump_reason"),
                    "head": texts[:24],
                }
            continue
        dead_streak = 0
        if _on_target(ui, texts):
            return {
                "ok": True,
                "ui": ui,
                "texts": texts,
                "swipes": total,
                "via": f"scroll_{way}",
                "dump_ok": True,
            }
        parents = _parents(ui, texts)
        sig = tuple(parents)
        if sig == last_sig:
            stuck += 1
        else:
            stuck = 0
            last_sig = sig
        if stuck >= 2:
            if from_top and way == "up":
                way = "down"
                from_top = False
                stuck = 0
                continue
            if not flipped:
                way = "down" if way == "up" else "up"
                flipped = True
                stuck = 0
                continue
            break
        fresh = rail_scroll_direction(parents, label, order)
        if fresh in {"up", "down"} and not from_top:
            way = fresh
    return {
        "ok": label in texts,
        "ui": ui,
        "texts": texts,
        "swipes": total,
        "via": "exhausted",
        "dump_ok": not _dead(ui, texts),
        "head": texts[:24],
    }


def atom_tap_all_channels(
    instance: dict[str, Any],
    obs: dict[str, Any],
    *,
    root: Path | None = None,
    traj_id: str = "adhoc",
    step: int = 0,
    need_us_sports: bool = True,
    need_section: str | None = None,
) -> dict[str, Any]:
    """Land All channels + scroll left rail to the route parent.

    ESPN: default ``need_us_sports=True`` (must see US SPORTS).
    FOX NEWS / CNN: ``need_section='US NEWS'`` — never scroll away to Sports.
    """
    texts = list(obs["texts"] or [])
    ui = obs["ui"]
    want = (
        re.sub(r"\s+SECTION$", "", (need_section or "").strip(), flags=re.I)
        or ("US SPORTS" if need_us_sports else "")
    )
    # Already inside the News *grid* — do not scroll to a sibling.
    # Left-rail "US NEWS" alone is not enough: Sports/ESPN+ grids keep that
    # label visible and used to skip the parent walk (FOX open saw ESPN+).
    if want == "US NEWS" and _section_open_confirmed(texts, "US NEWS"):
        return {
            "ok": True,
            "op": "tap_all_channels",
            "skipped": True,
            "need_section": want,
            "us_sports_visible": False,
            "lesson": "US NEWS grid already open — skipped Sports scroll.",
        }
    if want in {"", "US SPORTS"} and _rail_has_us_sports(texts):
        return {
            "ok": True,
            "op": "tap_all_channels",
            "skipped": True,
            "us_sports_visible": True,
            "lesson": "US SPORTS already on the left rail.",
        }
    if (
        want
        and want not in {"US SPORTS", "US NEWS"}
        and _section_label_visible(texts, want)
    ):
        return {
            "ok": True,
            "op": "tap_all_channels",
            "skipped": True,
            "need_section": want,
            "us_sports_visible": False,
            "lesson": (
                f"{want} already on the left rail "
                f"(matched {_section_labels(want) & {t.upper() for t in texts}}) "
                "— skipped Sports scroll."
            ),
        }
    wrong = _wrong_us_parent(texts)
    if wrong:
        # Force rail scroll past the wrong parent toward the target.
        pass
    if "All channels" not in texts and not _rail_chrome_visible(texts):
        return {
            "ok": False,
            "op": "tap_all_channels",
            "error": "all_channels_not_visible",
            "lesson": (
                "All channels not visible and US * parents missing — still on Favorites/NFL/Search. "
                "ensure_guide must land on the guide rail first."
            ),
        }
    tapped = None
    # Only tap All channels when Favorites/NFL pack is selected — not when already on it
    # (retap collapses the rail and the target parent never appears).
    if "All channels" in texts and (
        "NFL TEAMS/CHANNELS" in texts or "NFL A" in texts or "Favorites" in texts
    ):
        tapped = _tap_text(instance, ui, "All channels")
        time.sleep(1.0)
    root = root or ensure_data_layout()
    probe = root / "work" / "streamers_nav" / traj_id
    probe.mkdir(parents=True, exist_ok=True)
    scroll_label = want or "US SPORTS"
    scrolled = scroll_left_rail_for_label(
        instance,
        label=scroll_label,
        probe=probe,
        tag=f"{step:02d}_allch_{scroll_label.replace(' ', '_').lower()}",
    )
    texts_after = list(scrolled.get("texts") or [])
    if scroll_label == "US SPORTS":
        ok_scroll = bool(scrolled.get("ok")) and _rail_has_us_sports(texts_after)
    elif scroll_label == "US NEWS":
        ok_scroll = bool(scrolled.get("ok")) and (
            "US NEWS" in texts_after or _section_open_confirmed(texts_after, "US NEWS")
        )
    else:
        # Locals: rail shows ``US CBS SECTION`` while scroll_label is ``US CBS``.
        ok_scroll = bool(scrolled.get("ok")) and _section_label_visible(
            texts_after, scroll_label
        )
    wrong = _wrong_us_parent(texts_after)
    if not ok_scroll:
        return {
            "ok": False,
            "op": "tap_all_channels",
            "tap": tapped,
            "us_sports_visible": False,
            "need_section": scroll_label,
            "wrong_parent": wrong,
            "scroll": {k: scrolled.get(k) for k in ("ok", "swipes", "via", "head")},
            "texts_head": texts_after[:20],
            "error": f"{scroll_label.lower().replace(' ', '_')}_not_visible_after_rail_scroll",
            "lesson": (
                f"Rail scroll exhausted without {scroll_label}"
                + (f" (stuck under {wrong})" if wrong else "")
                + ". Refuse soft-success — open_section must not hunt under the wrong parent."
            ),
        }
    return {
        "ok": True,
        "op": "tap_all_channels",
        "tap": tapped,
        "us_sports_visible": scroll_label == "US SPORTS",
        "need_section": scroll_label,
        "scroll": {k: scrolled.get(k) for k in ("ok", "swipes", "via", "head")},
        "lesson": f"Scrolled left rail to {scroll_label} after All channels.",
    }


def _match_section_label(texts: list[str], section: str) -> str | None:
    """Match rail label or dashed ``-------GROUP-------`` for the *requested* parent.

    Never match a sibling parent (US SPORTS must not win when opening
    US ENTERTAINMENT for TNT). Never match long EPG program titles.
    """
    want = re.sub(r"\s+SECTION$", "", section.strip(), flags=re.I).strip()
    want_l = want.lower()
    aliases = {
        section.lower(),
        want_l,
        f"{want_l} section",
        f"-------{want_l}-------",
        f"-------{want_l} section-------",
    }
    # Legacy sports aliases only when that is the requested section.
    if want_l == "us sports":
        aliases.update(
            {
                "us sports section",
                "us sports",
                "-------us sports section-------",
                "-------us sports-------",
            }
        )
    scored: list[tuple[int, str]] = []
    for t in texts:
        tl = t.strip().lower()
        # Must be short group/section chrome — not a long EPG title
        if len(t) > 48 or " | " in t or re.search(r"\d{1,2}:\d{2}", t):
            continue
        if "max" in tl:
            continue
        if tl in aliases:
            scored.append((100, t))
            continue
        if tl.startswith("-------") and want_l in tl:
            scored.append((90, t))
            continue
        if tl.endswith("section") and want_l in tl:
            scored.append((95, t))
    if not scored:
        return None
    return max(scored, key=lambda x: x[0])[1]


def _section_label_xy(ui: ET.Element | None, label: str) -> tuple[int, int, int] | None:
    """Return (x, y, y1) for a tappable rail/header label. Prefer left-pane rail."""
    if ui is None or not label:
        return None
    hits: list[tuple[int, int, int, int]] = []  # score, x, y, y1
    for node in ui.iter("node"):
        text = (node.attrib.get("text") or "").strip()
        if text != label:
            continue
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds") or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        # Far-right EPG echoes are never the genre parent.
        if cx >= 900:
            continue
        score = 10
        if 100 <= y1 <= 700:
            score += 50
        # Left group rail ~[93,514] (x≈200–450). Mid/wide chips are weaker.
        if 90 <= cx <= 480:
            score += 40
        elif 480 < cx <= 780:
            score += 10
        if y1 < 90:
            score -= 40  # clipped under top chrome — hard to tap
        hits.append((score, cx, cy, y1))
    if not hits:
        return None
    hits.sort(key=lambda h: h[0], reverse=True)
    _, cx, cy, y1 = hits[0]
    return (cx, cy, y1)


def _center_rail_label(
    instance: dict[str, Any],
    ui: ET.Element,
    label: str,
    *,
    probe: Path,
    step: int,
) -> ET.Element:
    """If the rail label is clipped at the top/bottom, swipe it into mid-rail."""
    for i in range(6):
        xy = _section_label_xy(ui, label)
        if xy is None:
            return ui
        cx, cy, y1 = xy
        # Parent names sit in the left column (center about x 307). A label
        # already in that band is tappable. Swiping x 580 moves the channel grid.
        if 140 <= y1 <= 620 and 90 <= cx <= 520:
            return ui
        if cx > 520:
            return ui
        if y1 < 140:
            # Label under top chrome — pull content down (finger up→down).
            adb(instance, ["shell", "input", "swipe", "307", "280", "307", "620", "260"])
        else:
            adb(instance, ["shell", "input", "swipe", "307", "620", "307", "280", "260"])
        time.sleep(0.35)
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_center_rail_{i}.xml")
    return ui


# Grid children that prove US SPORTS — never US ENTERTAINMENT (BBC/AWE/…) or All.
_US_SPORTS_CHILD_MARKERS = (
    "US: ESPN",
    "US: ESPN 2",
    "US: ESPN2",
    "US: ESPNEWS",
    "US: CBS SPORTS",
    "US: NBC SPORTS",
    "US: FOX SPORTS",
    "US: MLB NETWORK",
    "US: NBA TV",
    "US: NFL NETWORK",
    "US: GOLF",
    "US: TENNIS",
    "US: DAZN",
    "US: COURT SPORTS",
    "US: CHICAGO SPORTS",
    "US: DETROIT SPORTS",
)


_US_ENTERTAINMENT_CHILD_MARKERS = (
    "US: TNT",
    "US: TBS",
    "US: USA",
    "US: AMC",
    "US: FX",
    "US: A&E",
    "US: BRAVO",
    "US: COMEDY",
    "US: MTV",
    "US: VH1",
    "US: BET",
    "US: FREEFORM",
)


def _section_open_confirmed(texts: list[str], section: str) -> bool:
    """True only when the *grid* shows the parent group, not merely the left-rail label."""
    want = re.sub(r"\s+SECTION$", "", section.strip(), flags=re.I).upper()
    dashed = f"-------{want}-------"
    joined_u = " | ".join(texts).upper()
    # Dashed headers alone are not proof for News — that chip stays on the
    # left rail while Sports owns the grid. Sports/Entertainment still allow
    # the dashed short-circuit because their children are denser on-screen.
    if want not in {"US NEWS"}:
        for t in texts:
            tl = t.strip()
            tu = tl.upper()
            if tu == dashed or tu == f"-------{want} SECTION-------":
                return True
    if want == "US SPORTS":
        # Reject Entertainment / other US * parents mistaken for Sports.
        if _wrong_us_parent(texts) and "US SPORTS" not in texts:
            return False
        if "US ENTERTAINMENT" in texts and "US SPORTS" not in texts:
            return False
        # Only sports children count — bare ``US:`` hits Entertainment too.
        for m in _US_SPORTS_CHILD_MARKERS:
            if m.upper() in joined_u:
                return True
        return False
    if want == "US ENTERTAINMENT":
        # TNT / TBS / USA live under Entertainment — not US SPORTS.
        if "US SPORTS" in texts and "US ENTERTAINMENT" not in texts:
            return False
        for m in _US_ENTERTAINMENT_CHILD_MARKERS:
            if m.upper() in joined_u:
                return True
        # Any US: row while Entertainment chrome is up.
        if "US ENTERTAINMENT" in texts and any(t.startswith("US:") for t in texts):
            return True
        return False
    if want == "US NEWS":
        # FOX NEWS / CNN / MSNBC live under US NEWS — not Sports / Entertainment / ABC SECTION.
        if any(
            p in texts and "US NEWS" not in texts
            for p in ("US SPORTS", "US ENTERTAINMENT", "US ABC SECTION")
        ):
            return False
        # ESPN+ / Sports children on the grid prove we are NOT in News.
        sports_poison = (
            "ESPN+ SECTION",
            "ESPN UNLIMITED",
            "ESPN+ SPORTS",
            "US: ESPN",
            "US: ESPN 2",
            "US: ESPNU",
            "MAX SPORTS",
            "US SPORTS",
        )
        if any(m.upper() in joined_u for m in sports_poison):
            return False
        news_markers = (
            "US: FOX NEWS",
            "US: CNN",
            "US: MSNBC",
            "US: CNBC",
            "US: HLN",
            "US: NEWSMAX",
            "US: OAN",
        )
        # Prefer exact US: news children — bare "CNN"/"FOX NEWS" matched sports chrome.
        has_news_child = any(m.upper() in joined_u for m in news_markers)
        if has_news_child:
            return True
        # Dashed -------US NEWS------- alone is not enough — that label sits on
        # the left rail while the grid still shows Sports (CNN open then fails).
        # Do NOT treat left-rail "US NEWS" + arbitrary US: rows as open — Sports
        # grids often keep News visible on the rail while showing VSIN/WILLOW.
        return False
    # Local DMA parents (US CBS SECTION, …): left-rail label alone is NOT open.
    # Sports grids keep ``US CBS SECTION`` visible on the rail while showing
    # ESPN rows — that false confirm skipped the parent walk and broke locals.
    local_bases = {"US CBS", "US ABC", "US NBC", "US FOX", "US CW/MY/PBS"}
    if want in local_bases:
        # A CBS row must not count as an ABC section just because the ABC
        # label is sitting on the rail beside it.
        nets = _local_nets_for_section(want)
        local_children = any(_row_is_local_child(t, nets) for t in texts)
        return bool(local_children) and (
            _section_label_visible(texts, want) or dashed in joined_u
        )

    # Generic parent: dashed header or parent label (+ optional `` SECTION``)
    # plus any US:/LAT: child rows.
    label_hit = dashed in joined_u or _section_label_visible(texts, want)
    if label_hit:
        if any(t.startswith("US:") or t.startswith("LAT:") for t in texts):
            return True
    return False


def _local_nets_for_section(section: str) -> tuple[str, ...]:
    want = re.sub(r"\s+SECTION$", "", (section or "").strip(), flags=re.I).upper()
    if want == "US CW/MY/PBS":
        return ("CW", "MY", "PBS")
    for net in ("CBS", "ABC", "NBC", "FOX"):
        if want == f"US {net}":
            return (net,)
    return ()


def _row_is_local_child(text: str, nets: tuple[str, ...]) -> bool:
    """True when a guide row is a station of one of ``nets``."""
    if not nets:
        return False
    up = text.upper()
    if text.startswith("LAT:"):
        return any(n in up for n in nets)
    if "|" not in text:
        return False
    tail = up.split("|")[-1]
    return any(n in tail for n in nets)


def _open_local_grid_net(texts: list[str]) -> str | None:
    """Network of the station list on screen, if a local child grid is open."""
    for net in ("CBS", "NBC", "ABC", "FOX"):
        if any(
            f"{net} LOCALS" in t.upper() or _row_is_local_child(t, (net,))
            for t in texts
        ):
            return net
    return None


def channel_pack_open(texts: list[str]) -> bool:
    """True when a numbered channel pack is still the grid.

    One Back from inside Amazon opens the left menu and leaves AMZN / MAX-US
    rows on screen. Those rows mean the parent rail is not up yet.
    """
    for raw in texts:
        up = str(raw).strip().upper()
        if up.startswith(("AMZN", "MAX-US", "MAX US")):
            return True
    return False


def pack_blocks_parent(texts: list[str], parent: str) -> bool:
    """A numbered pack is still up, and it is not the parent we want.

    Amazon rows stay when the target is AMAZON SPORTS. MAX-US rows do not.
    """
    if not channel_pack_open(texts):
        return False
    up = (parent or "").upper()
    amzn_rows = any(str(t).strip().upper().startswith("AMZN") for t in texts)
    if "AMAZON" in up and amzn_rows:
        return False
    return True


def parent_rail_visible(texts: list[str]) -> bool:
    """The left parent list is already on screen.

    One more Back opens the app drawer. The Back after that leaves Streamers.
    Channel rows stay up either way, so this is the place to stop and scroll.
    """
    for raw in texts:
        up = str(raw).strip().upper()
        if up in {"ALL CHANNELS", "FAVORITES"}:
            return True
        # After the list scrolls, Favorites leaves and the section names remain.
        if up.endswith(" SECTION"):
            return True
    return False


def _needs_back_to_parent(texts: list[str], section: str) -> bool:
    """Inside another parent's station list. Back returns to the parent rail.

    A row of the wanted network means this list is already that parent.
    Do not Back out of it because some other network's text is also on screen.
    """
    want = _local_nets_for_section(section)
    if want and any(
        f"{net} LOCALS" in str(t).upper() or _row_is_local_child(str(t), want)
        for net in want
        for t in texts
    ):
        return False
    grid = _open_local_grid_net(texts)
    if not grid:
        return False
    if want:
        return grid not in want
    return True


def _focus_in_channel_row(ui: ET.Element | None, section: str) -> bool:
    """True when the highlight is a channel row, not the parent label."""
    if ui is None:
        return False
    want = (section or "").strip().upper()
    for node in ui.iter("node"):
        if node.attrib.get("selected") != "true":
            continue
        text = (node.attrib.get("text") or "").strip()
        if not text:
            continue
        up = text.upper()
        if up == want or (up.startswith("-------") and want in up):
            return False
        if " | " in text or up.startswith("AMZN") or re.fullmatch(r"\d+", text):
            return True
    return False


def _still_on_wrong_locals(texts: list[str], *, want_section: str | None = None) -> bool:
    """CBS/NBC/FOX DMA grid or wrong US * parent — target section open did not stick."""
    want = re.sub(r"\s+SECTION$", "", (want_section or "").strip(), flags=re.I).upper()
    joined = " | ".join(texts[:40]).upper()
    # Opening a local DMA parent — ``| CBS -`` rows ARE the children, not poison
    # (default markers below treated them as wrong when want was sports/news).
    if want in {"US CBS", "US ABC", "US NBC", "US FOX", "US CW/MY/PBS"}:
        return not _section_open_confirmed(texts, want)
    if want == "US ENTERTAINMENT":
        if "US: TNT" in joined or "-------US ENTERTAINMENT-------" in joined:
            return False
        if "US ENTERTAINMENT" in texts and any(t.startswith("US:") for t in texts):
            return False
        # Still on sports or DMA locals = wrong for TNT.
        if "US SPORTS" in texts and "US ENTERTAINMENT" not in texts:
            return True
        markers = (
            "CBS LOCALS",
            "NBC LOCALS",
            "FOX LOCALS",
            "ABC LOCALS",
            "| CBS -",
            "| NBC -",
            "| FOX -",
            "| ABC -",
        )
        return any(m in joined for m in markers)
    if want == "US NEWS":
        # Inside US NEWS with US: cable children is success — never treat
        # ``US NEWS`` itself as a wrong sibling of sports (that aborted FOX NEWS/CNN).
        if _section_open_confirmed(texts, "US NEWS"):
            return False
        if any(
            m in joined
            for m in (
                "US FOX SECTION",
                "US ABC SECTION",
                "US CBS SECTION",
                "US NBC SECTION",
                "FOX LOCALS",
                "CBS LOCALS",
                "NBC LOCALS",
                "ABC LOCALS",
                "| FOX -",
                "| CBS -",
                "| NBC -",
                "| ABC -",
            )
        ):
            return True
        if "US SPORTS" in texts and "US NEWS" not in texts:
            return True
        return False
    if "US: ESPN" in joined or "-------US SPORTS-------" in joined:
        return False
    if _wrong_us_parent(texts):
        return True
    markers = (
        "CBS LOCALS",
        "NBC LOCALS",
        "FOX LOCALS",
        "ABC LOCALS",
        "| CBS -",
        "| NBC -",
        "| FOX -",
        "| ABC -",
        "US ENTERTAINMENT",
        "-------US ENTERTAINMENT-------",
    )
    return any(m in joined for m in markers)


def atom_open_section(
    instance: dict[str, Any],
    obs: dict[str, Any],
    *,
    section: str,
    root: Path,
    traj_id: str,
    step: int,
) -> dict[str, Any]:
    """Find parent on left rail or dashed header, tap the *label* (not a huge parent), verify children."""
    probe = root / "work" / "streamers_nav" / traj_id
    ui = obs["ui"]
    texts = list(obs.get("texts") or [])
    backed = False
    want_nets = _local_nets_for_section(section)
    in_amazon = "AMAZON" in section.upper() and any(
        str(t).upper().startswith("AMZN") for t in texts
    )
    if in_amazon or (
        want_nets and any(_row_is_local_child(str(t), want_nets) for t in texts)
    ):
        return {
            "ok": True,
            "op": "open_section",
            "section": section,
            "matched_label": section,
            "mode": "already_in_section",
            "skipped_negatives": [],
            "tap": None,
            "verified_children": True,
            "backed_to_parent": False,
            "lesson": f"Already inside {section}. Select the child row.",
        }
    # Focus is in some other station list. Back once lands on the parent rail.
    # Tapping another parent from inside the list does not change section.
    # A highlighted row of the section we want is not that case.
    # The daily parent read's left column is already open when several
    # section names sit at x 140–474. Station rows of the old section stay
    # on the right. Another Back from there opens the app drawer.
    from .guide_catalog import parent_column_open

    if not parent_column_open(ui) and (
        _needs_back_to_parent(texts, section)
        or (_focus_in_channel_row(ui, section) and not want_nets)
    ):
        atom_back(instance)
        backed = True
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_back_to_parent.xml")
        texts = _texts(ui)
    found = None
    mode = "rail"
    negs: list[str] = []
    # Already on rail (``US ABC SECTION`` visible) — do not scroll or the
    # sports grid hunt buries the parent (saw country list / VSIN instead).
    found = _match_section_label(texts, section)
    if found:
        mode = "rail_or_visible"
    # Pass A: dedicated left-rail scroll only when the parent is missing.
    if not found:
        scrolled = scroll_left_rail_for_label(
            instance,
            label=re.sub(r"\s+SECTION$", "", section.strip(), flags=re.I),
            probe=probe,
            tag=f"{step:02d}_open_section",
            max_swipes=30,
        )
        ui = scrolled.get("ui") or ui
        texts = list(scrolled.get("texts") or _texts(ui))
        found = _match_section_label(texts, section)
        if found:
            mode = "rail_or_visible"
    # Pass B: scroll main channel grid for dashed headers / flat US: list
    if not found:
        mode = "grid_header"
        empty_streak = 0
        for attempt in range(36):
            texts = _texts(ui)
            if _dump_texts_empty(texts):
                empty_streak += 1
                if empty_streak >= 2:
                    return {
                        "ok": False,
                        "op": "open_section",
                        "section": section,
                        "error": "consecutive_empty_dumps",
                        "empty_streak": empty_streak,
                        "attempt": attempt,
                        "lesson": (
                            "uiautomator returned empty hierarchy twice during section open — "
                            "abort route (do not hunt under blind dumps)."
                        ),
                    }
            else:
                empty_streak = 0
            found = _match_section_label(texts, section)
            if found:
                break
            # Only accept sports children / -------US SPORTS------- — never Entertainment.
            if _section_open_confirmed(texts, section) and not _still_on_wrong_locals(
                texts, want_section=section
            ):
                found = section
                mode = "sports_children_visible"
                break
            negs = [t for t in texts if "MAX SPORTS" in t.upper() or "AMZN" in t.upper()][:4]
            # Prefer left-rail swipes while a wrong US * parent is selected.
            if _wrong_us_parent(texts):
                adb(instance, ["shell", "input", "swipe", "580", "720", "580", "380", "420"])
            else:
                adb(instance, ["shell", "input", "swipe", "900", "820", "900", "280", "480"])
            time.sleep(0.45)
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_grid_scroll_{attempt}.xml")
    if not found:
        seen = [
            t
            for t in texts
            if "SECTION" in t.upper()
            or t.startswith("US ")
            or re.fullmatch(r"-{3,}.+-{3,}", t.strip())
            or t.upper() in {"MAX SPORTS", "AMAZON SPORTS"}
        ][:24]
        return {
            "ok": False,
            "op": "open_section",
            "section": section,
            "error": "section_not_found",
            "seen_sections": seen,
            "lesson": (
                f"Could not find {section}. Grid often shows -------GROUP------- headers "
                f"(saw MAX SPORTS packs — those are the WRONG feed for national ads). "
                f"Playlist may lack a US SPORTS group; confirm in Streamers groups list."
            ),
        }

    # A visible rail name or -------SECTION------- header is not "inside".
    # Click the parent, then move right into its channel list.
    confirmed = False
    last_tap: dict[str, Any] | None = None
    after_texts: list[str] = []
    empty_streak = 0
    for attempt in range(4):
        # Top-clipped rail chips (y≈40) look like the parent but refuse taps —
        # center into mid-rail before striking.
        ui = _center_rail_label(instance, ui, found, probe=probe, step=step)
        found = _match_section_label(_texts(ui), section) or found
        rail_xy = _section_label_xy(ui, found)
        last_tap = None
        if rail_xy is not None and rail_xy[2] >= 100:
            x, y, _y1 = rail_xy
            rc, _ = adb(instance, ["shell", "input", "tap", str(x), str(y)])
            last_tap = {"ok": rc == 0, "text": found, "xy": [x, y], "via": "rail_xy_centered"}
        if not last_tap:
            last_tap = (
                _tap_text(instance, ui, found, contains=False, prefer="rail")
                or _tap_text(instance, ui, found, contains=True, prefer="rail")
                or _tap_text(instance, ui, found, contains=False)
                or _tap_text(instance, ui, found, contains=True)
            )
        time.sleep(1.4)
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_section_verify_{attempt}.xml")
        after_texts = _texts(ui)
        if _dump_texts_empty(after_texts):
            empty_streak += 1
            if empty_streak >= 2:
                return {
                    "ok": False,
                    "op": "open_section",
                    "section": section,
                    "matched_label": found,
                    "error": "consecutive_empty_dumps",
                    "empty_streak": empty_streak,
                    "tap": last_tap,
                    "lesson": (
                        "Empty dumps after section tap — abort (Bug 2 cascade). "
                        "Do not keep hunting under blind UI."
                    ),
                }
        else:
            empty_streak = 0
        after_place = classify_place(after_texts)["place"]
        # Accidental player open (huge parent hit-target) — Back, then retap the label.
        if after_place in {"player", "player_or_blank"} or (
            "TV guide" in after_texts and "FHD" in after_texts
        ):
            atom_back(instance)
            time.sleep(0.8)
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_section_back_player_{attempt}.xml")
            after_texts = _texts(ui)
        if _section_open_confirmed(after_texts, section) and not _still_on_wrong_locals(
            after_texts, want_section=section
        ):
            # guide_rail after a "confirm" means we only saw the left-rail chip —
            # children must be on a section grid / list for open_row to work.
            place_now = classify_place(after_texts).get("place")
            # Locals use ``ST | CITY | NET - CALLS`` rows (not US:/LAT: prefixes).
            local_dma = any(
                "|" in t
                and any(
                    tok in t.upper()
                    for tok in ("CBS", "ABC", "NBC", "FOX", "CW", "MY", "PBS")
                )
                for t in after_texts
            )
            if place_now in {"section_grid", "section_list", "guide_like"} or any(
                t.startswith("US:") or t.startswith("LAT:") for t in after_texts
            ) or local_dma:
                confirmed = True
                break
        # Rail label visible but grid unchanged — nudge and retap (tight target via _tap_text).
        adb(instance, ["shell", "input", "swipe", "160", "500", "160", "350", "250"])
        time.sleep(0.35)
        ui = _dump_ui_soft(instance, probe / f"{step:02d}_section_retarget_{attempt}.xml")
        found = _match_section_label(_texts(ui), section) or found

    if not confirmed:
        return {
            "ok": False,
            "op": "open_section",
            "section": section,
            "matched_label": found,
            "mode": mode,
            "error": "section_tap_did_not_open_children",
            "tap": last_tap,
            "after_head": after_texts[:24],
            "lesson": (
                f"Tapped '{found}' but grid still looks like locals/other group — "
                f"not inside {section}. Parent open must show US: children (or -------{section}-------), "
                f"not only the left-rail label."
            ),
        }
    return {
        "ok": True,
        "op": "open_section",
        "section": section,
        "matched_label": found,
        "mode": mode,
        "skipped_negatives": negs,
        "tap": last_tap,
        "verified_children": True,
        "backed_to_parent": backed,
        "lesson": (
            f"Opened '{found}' via {mode} and verified parent children. "
            f"Section headers look like -------US SPORTS-------; rail taps must hit the label, "
            f"not the center of a huge clickable parent."
        ),
    }


def _child_column_x(ui: ET.Element | None) -> int | None:
    """Midpoint of the channel-name column, left of the program grid."""
    if ui is None:
        return None
    names: list[int] = []
    other: list[int] = []
    for node in ui.iter("node"):
        text = (node.attrib.get("text") or "").strip()
        if not text or text.startswith("-------") or text.endswith(" SECTION"):
            continue
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds") or "")
        if not m:
            continue
        x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
        if y2 - y1 > 90 or len(text) < 4:
            continue
        mid = (x1 + x2) // 2
        if text.upper().startswith("AMZN") or " | " in text:
            names.append(mid)
        elif x1 >= 850:
            other.append(mid)
    xs = names or other
    if not xs:
        return None
    xs.sort()
    return xs[len(xs) // 2]


def atom_open_row(
    instance: dict[str, Any],
    obs: dict[str, Any],
    *,
    match: str,
    prefer: list[str] | None = None,
    reject: list[str] | None = None,
    avoid_substr: list[str] | None = None,
    root: Path,
    traj_id: str,
    step: int,
    visible_only: bool = False,
    require_sports_parent: bool = True,
) -> dict[str, Any]:
    probe = root / "work" / "streamers_nav" / traj_id
    ui = obs["ui"]
    best: tuple[int, str] | None = None
    rejected: list[str] = []
    seen_espn: list[str] = []

    def _score_visible(dump_ui: Any) -> tuple[int, str] | None:
        texts = _texts(dump_ui)
        scored: list[tuple[int, str]] = []
        for t in texts:
            if "espn" in t.lower():
                seen_espn.append(t)
            s = score_row(
                t,
                match=match,
                prefer=prefer,
                reject=reject,
                avoid_substr=avoid_substr,
            )
            if s <= -10_000 and match.lower() in t.lower():
                rejected.append(t)
            elif s >= 10:
                scored.append((s, t))
        return max(scored, key=lambda x: x[0]) if scored else None

    texts0 = _texts(ui)
    joined0 = " | ".join(texts0).upper()
    if any(x in joined0 for x in ("POPULAR GAMES", "SEARCH FOR GAMES", "BLUESTACKS")):
        return {
            "ok": False,
            "op": "open_row",
            "match": match,
            "error": "bluestacks_home",
            "lesson": "On BlueStacks home — refuse grid hunt; relaunch Streamers / ensure_guide first.",
        }
    wrong = _wrong_us_parent(texts0)
    sports_ok = _section_open_confirmed(texts0, "US SPORTS") or any(
        m.upper() in joined0 for m in _US_SPORTS_CHILD_MARKERS
    )
    if require_sports_parent and not sports_ok:
        return {
            "ok": False,
            "op": "open_row",
            "match": match,
            "error": "wrong_parent",
            "wrong_parent": wrong or "not_us_sports",
            "lesson": (
                f"Not on US SPORTS grid (saw {wrong or texts0[:8]}) — refuse to hunt '{match}'. "
                "Open the US SPORTS parent first."
            ),
        }

    # Already on screen (common after a stuck guide with ESPN visible) — pick it.
    # Do NOT scroll-to-top first; that throws the visible row off-screen.
    best = _score_visible(ui)
    # Parent rail labels sit around x 414–748. Channel rows (AMZN 01, AL | …)
    # sit around x 967–1229. Swiping x 560 scrolls the parent rail and leaves
    # the section. Scroll the channel column.
    _CX_CANDIDATES = (1100, 1000, 1200, 900)
    _CX = _child_column_x(ui) or _CX_CANDIDATES[0]

    def _us_child_letter(texts: list[str]) -> str:
        for t in texts:
            if t.startswith("US: ") and len(t) > 4:
                ch = t[4].upper()
                if ch.isalpha():
                    return ch
        return ""

    # Target letter for alphabet seek (FOX NEWS → F, CNN → C). Early-letter
    # rows on screen (CNN) while hunting F means we must scroll toward Z, not A.
    _m_letter = ""
    for tok in re.findall(r"[A-Za-z]", match.replace("US:", "").replace("LAT:", "")):
        _m_letter = tok.upper()
        break

    if not best and not visible_only:
        # Jump toward top of section (A…) so early alphabet children are not skipped.
        # Exception: mid/late alphabet targets (F…) — if we already see early letters,
        # skip the A-seek and scroll toward the target letter instead.
        head_letter = _us_child_letter(_texts(ui))
        skip_top = bool(
            _m_letter
            and head_letter
            and head_letter < _m_letter
            and not require_sports_parent
        )
        prev_head = ""
        if not skip_top:
            for i in range(14):
                adb(instance, ["shell", "input", "swipe", str(_CX), "300", str(_CX), "850", "350"])
                time.sleep(0.35)
                ui = _dump_ui_soft(instance, probe / f"{step:02d}_grid_top_{i}.xml")
                texts_top = _texts(ui)
                head = " | ".join(t for t in texts_top if t.startswith("US: "))[:120]
                if any(x in " | ".join(texts_top).upper() for x in ("POPULAR GAMES", "SEARCH FOR GAMES")):
                    break
                best = _score_visible(ui)
                if best:
                    break
                # If the list did not move, reverse swipe direction once.
                if head == prev_head and i == 3:
                    for j in range(10):
                        adb(instance, ["shell", "input", "swipe", str(_CX), "850", str(_CX), "300", "350"])
                        time.sleep(0.35)
                        ui = _dump_ui_soft(instance, probe / f"{step:02d}_grid_top_rev_{j}.xml")
                        best = _score_visible(ui)
                        if best:
                            break
                    if best:
                        break
                prev_head = head
    if not best and not visible_only:
        # Large swipes skip alphabetical neighbors (US: ESPN → jumps over US: ESPN 2
        # straight to DEPORTES / ESPNU). Fine-scroll once ESPN* cluster is visible.
        match_norm = re.sub(r"\s+", " ", match.lower().replace("espn2", "espn 2")).strip()
        prev_grid_head = ""
        stuck_n = 0
        cx_i = 0
        back_steps = 0
        for attempt in range(36):
            texts = _texts(ui)
            joined_u = " | ".join(texts).upper()
            if any(x in joined_u for x in ("POPULAR GAMES", "SEARCH FOR GAMES")):
                break
            # Dashed -------US SPORTS------- scrolls off mid-list; keep going while
            # rail chip or US: children remain. Abort only on clear wrong parent/home.
            still_sports = (
                "US SPORTS" in texts
                or any(t.startswith("US: ") for t in texts)
                or _section_open_confirmed(texts, "US SPORTS")
            )
            if require_sports_parent and not still_sports:
                break
            if (
                require_sports_parent
                and _wrong_us_parent(texts)
                and "US SPORTS" not in texts
                and not any(t.startswith("US: ") for t in texts)
            ):
                break
            best = _score_visible(ui)
            if best:
                break
            grid_head = " | ".join(t for t in texts if t.startswith("US: "))[:160]
            if grid_head and grid_head == prev_grid_head:
                stuck_n += 1
                if stuck_n >= 2:
                    cx_i = (cx_i + 1) % len(_CX_CANDIDATES)
                    _CX = _CX_CANDIDATES[cx_i]
                    stuck_n = 0
            else:
                stuck_n = 0
            prev_grid_head = grid_head
            espn_rows = [
                t
                for t in texts
                if re.search(r"US:\s*ESPN", t, re.I) or t.strip().upper() in {"ESPN", "ESPN 2", "ESPN2"}
            ]
            near_cluster = bool(espn_rows)
            # Overshoot: later ESPN siblings visible, target not — nudge back toward A.
            if near_cluster and match_norm:
                joined = " | ".join(espn_rows).lower()
                target_hit = match_norm in re.sub(r"\s+", " ", joined.replace("espn2", "espn 2"))
                later = any(
                    x in joined
                    for x in ("deportes", "espnu", "espn u", "espnews", "the ocho", "espn 8")
                )
                if later and not target_hit:
                    # One short step from the channel rows, toward A. A swipe
                    # that starts near y=380 is above the list and does not
                    # move it; repeating that swipe left Deportes on screen.
                    if back_steps >= 6:
                        break
                    adb(instance, ["shell", "input", "swipe", str(_CX), "700", str(_CX), "920", "280"])
                    time.sleep(0.45)
                    ui = _dump_ui_soft(instance, probe / f"{step:02d}_grid_back_{attempt}.xml")
                    after = " | ".join(t for t in _texts(ui) if t.startswith("US: "))[:160]
                    back_steps += 1
                    if after == grid_head:
                        break
                    continue
            if near_cluster:
                # Fine step — coarse swipe skips US: ESPN 2 between ESPN and Ocho.
                adb(instance, ["shell", "input", "swipe", str(_CX), "680", str(_CX), "480", "320"])
                time.sleep(0.4)
            else:
                # Medium step toward E… (full-page jumps over the ESPN cluster).
                adb(instance, ["shell", "input", "swipe", str(_CX), "780", str(_CX), "380", "420"])
                time.sleep(0.45)
            ui = _dump_ui_soft(instance, probe / f"{step:02d}_grid_scroll_{attempt}.xml")
    if not best:
        return {
            "ok": False,
            "op": "open_row",
            "match": match,
            "error": "no_allowed_row",
            "rejected_examples": rejected[:8],
            "seen_espn": seen_espn[:12],
            "lesson": (
                f"No allowed row matching {match}. Rejected pack titles (e.g. MAX SPORTS) stay "
                "out of the national-linear corpus — keep scrolling US Sports or fix playlist."
                + (f" Saw ESPN-ish: {seen_espn[:6]}" if seen_espn else " No ESPN* text in any scroll dump.")
            ),
        }
    score, title = best
    # Prefer channel-column target; bare _tap_text often returns None when the only
    # dump hit is an EPG echo (x≥850) with a crushed score.
    tapped = (
        _tap_text(instance, ui, title, contains=False, prefer="channel")
        or _tap_text(instance, ui, title, contains=True, prefer="channel")
        or _tap_text(instance, ui, title, contains=False)
        or _tap_text(instance, ui, title, contains=True)
    )
    tap_via = "tap_text" if tapped else None
    if not tapped:
        xy = _channel_tap_xy(ui, title)
        if xy is None and ":" in title:
            # Soft match: any node whose text contains the child label.
            for node in ui.iter("node"):
                t = (node.attrib.get("text") or "").strip()
                if title.lower() in t.lower() or t.lower() in title.lower():
                    xy = _channel_tap_xy(ui, t)
                    if xy:
                        break
        if xy is not None:
            x, y = xy
            # Nudge into the title column if dump centered on a wide EPG cell.
            if x >= 850:
                x = 520
            rc, _ = adb(instance, ["shell", "input", "tap", str(x), str(y)])
            tapped = {"ok": rc == 0, "text": title, "xy": [x, y], "via": "channel_xy"}
            tap_via = "channel_xy"
    time.sleep(0.6)
    return {
        "ok": bool(tapped),
        "op": "open_row",
        "match": match,
        "chosen": title,
        "score": score,
        "rejected_examples": rejected[:8],
        "tap": tapped,
        "tap_via": tap_via,
        "lesson": (
            f"Chose '{title}' (score={score}). Reject list keeps MAX SPORTS / AMZN out when "
            "the goal is national US linear commercials."
            + ("" if tapped else " Tap target missing after score — refuse blind open.")
        ),
    }


def run_atom(
    op: str,
    instance: dict[str, Any],
    obs: dict[str, Any],
    params: dict[str, Any],
    *,
    root: Path,
    traj_id: str,
    step: int,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = state if state is not None else {}
    if op == "ensure_guide":
        return atom_ensure_guide(
            instance,
            obs,
            root,
            traj_id,
            step,
            need_us_sports=bool(params.get("need_us_sports", True)),
            need_section=(
                str(params["need_section"])
                if params.get("need_section") not in (None, "")
                else None
            ),
        )
    if op == "tap_left_nav":
        return atom_tap_left_nav(instance, obs, label=str(params.get("label") or "TV"))
    if op == "tap_all_channels":
        return atom_tap_all_channels(
            instance,
            obs,
            root=root,
            traj_id=traj_id,
            step=step,
            need_us_sports=bool(params.get("need_us_sports", True)),
            need_section=(
                str(params["need_section"])
                if params.get("need_section") not in (None, "")
                else None
            ),
        )
    if op == "open_section":
        result = atom_open_section(
            instance,
            obs,
            section=assert_parent_group(str(params.get("section") or PARENT_US_SPORTS), root),
            root=root,
            traj_id=traj_id,
            step=step,
        )
        if result.get("ok") and result.get("matched_label"):
            state["section_failed"] = False
            state["section_label"] = result.get("matched_label")
        elif params.get("optional"):
            state["section_failed"] = True
            result = {
                **result,
                "ok": True,
                "optional_failed": True,
                "lesson": (result.get("lesson") or "")
                + " OPTIONAL step failed — Search fallback is BANNED; fail closed on parent→child.",
            }
        else:
            state["section_failed"] = True
        return result
    if op == "search_channels":
        # Owner ban: Search is a broken picker for linears (no order). Never run it.
        return {
            "ok": False,
            "op": "search_channels",
            "error": "search_banned_for_linears",
            "lesson": (
                "SEARCH_BAN — never use Search to pick streams. "
                "Parent→child rail/grid only. Back out if search_ui appears."
            ),
        }
    if op == "open_row":
        if params.get("skip_if") == "search_channels_chose" and state.get("search_channels_chose"):
            return {
                "ok": True,
                "op": "open_row",
                "skipped": True,
                "chosen": state["search_channels_chose"],
                "lesson": "Row already chosen by search_channels — do not retap.",
            }
        row = atom_open_row(
            instance,
            obs,
            match=str(params.get("match") or "ESPN"),
            prefer=list(params.get("prefer") or []),
            reject=list(params.get("reject") or REJECT_NATIONAL_LINEAR),
            avoid_substr=list(params.get("avoid_substr") or []),
            root=root,
            traj_id=traj_id,
            step=step,
            require_sports_parent=bool(params.get("require_sports_parent", True)),
        )
        if row.get("chosen"):
            state["open_row_chose"] = row["chosen"]
        return row
    if op == "keyevent_open":
        # Owner-taught: double-tap the row we just chose (or visible US: child).
        match = (
            state.get("open_row_chose")
            or state.get("search_channels_chose")
            or params.get("match")
        )
        return atom_double_open_channel(
            instance, obs, match=str(match) if match else None
        )
    if op == "rematchimize":
        match = (
            state.get("open_row_chose")
            or state.get("search_channels_chose")
            or params.get("match")
        )
        return atom_rematchimize(
            instance, match=str(match) if match else None
        )
    if op == "double_open_channel":
        return atom_double_open_channel(
            instance, obs, match=str(params.get("match") or "") or None
        )
    if op == "back":
        return atom_back(instance)
    return {"ok": False, "op": op, "error": "unknown_atom"}


def run_route(
    route_id: str,
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    open_player: bool = True,
    save_as: str | None = None,
    use_vision_coach: bool = True,
) -> dict[str, Any]:
    """Execute a named route atom-by-atom; log a full learning trajectory.

    Vision coach (optional): at most 2 calls — once at route start, once if an
    atom fails. Never on healthy desk ticks; dumps still drive taps.
    """
    root = ensure_data_layout(root)
    routes = load_routes(root)
    route = (routes.get("routes") or {}).get(route_id)
    if not route:
        return {"ok": False, "error": f"unknown_route:{route_id}", "known": list((routes.get("routes") or {}))}
    if route.get("deprecated") or route.get("reject"):
        return {
            "ok": False,
            "error": "route_deprecated",
            "route": route,
            "lesson": route.get("why") or "This route is a negative example — do not run for capture.",
        }

    traj_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    instance = _ensure_instance(instance_id, root)
    steps_out: list[dict[str, Any]] = []
    atoms = list(route.get("atoms") or [])
    if not open_player:
        atoms = [a for a in atoms if a.get("op") != "keyevent_open"]

    obs = observe(instance, root=root, traj_id=traj_id, step=0, tag="start")
    _append(
        {
            "kind": "traj_start",
            "traj_id": traj_id,
            "route_id": route_id,
            "goal": route.get("goal"),
            "feed": route.get("feed"),
            "instance_id": instance_id,
            "utc": _now(),
            "place": obs["place"],
            "texts_head": obs["texts_head"],
            "frame": obs["frame"],
            "dump_ok": obs.get("dump_ok"),
            "dump_reason": obs.get("dump_reason"),
            "lesson": f"Start route {route_id}: {route.get('why')}",
        },
        root,
    )

    ok = True
    state: dict[str, Any] = {}
    child = str(route.get("child") or "")
    goal_parent = str(route.get("parent") or "")
    player_places = {"player", "player_chrome", "player_fullscreen", "player_or_blank"}
    coach_budget = 2 if use_vision_coach else 0
    coach_trace: list[dict[str, Any]] = []

    def _maybe_coach(trigger: str, step_n: int) -> dict[str, Any] | None:
        nonlocal obs, coach_budget
        if coach_budget <= 0 or not obs.get("frame"):
            return None
        try:
            from .vision_screen_coach import apply_coach_atom, coach_from_obs

            vision = coach_from_obs(
                obs,
                trigger=trigger,
                goal_parent=goal_parent or None,
                goal_child=child or None,
                root=root,
            )
            coach_budget -= 1
            hint = vision.get("hint") if isinstance(vision.get("hint"), dict) else None
            entry: dict[str, Any] = {
                "kind": "vision_coach",
                "traj_id": traj_id,
                "route_id": route_id,
                "trigger": trigger,
                "step": step_n,
                "ok": bool(vision.get("ok")),
                "hint": hint,
                "vision_error": vision.get("error"),
                "utc": _now(),
            }
            if hint and hint.get("accepted"):
                applied = apply_coach_atom(
                    instance,
                    obs,
                    hint,
                    root=root,
                    traj_id=traj_id,
                    step=step_n,
                    goal_parent=goal_parent or None,
                    goal_child=child or None,
                    route=route,
                    state=state,
                )
                entry["applied"] = {
                    k: applied.get(k) for k in ("ok", "op", "params", "lesson")
                }
                if applied.get("ok"):
                    time.sleep(0.4)
                    obs = observe(
                        instance,
                        root=root,
                        traj_id=traj_id,
                        step=step_n,
                        tag=f"post_coach_{trigger}",
                    )
                    entry["place_after"] = obs.get("place")
            _append(entry, root)
            coach_trace.append(entry)
            return entry
        except Exception as exc:  # noqa: BLE001
            entry = {
                "kind": "vision_coach",
                "traj_id": traj_id,
                "route_id": route_id,
                "trigger": trigger,
                "ok": False,
                "error": str(exc),
                "utc": _now(),
            }
            _append(entry, root)
            coach_trace.append(entry)
            return entry

    # Channel-nav trigger: one coach glance before walking the recipe.
    if (
        coach_budget
        and obs.get("place") not in player_places
        and obs.get("place") != "dump_dead"
        and obs.get("dump_ok") is not False
    ):
        _maybe_coach("nav_route_start", step_n=0)

    # Dump circuit / soft-fail — fullscreen STREAM OFFLINE / WebView blanks
    # a11y (empty hierarchy). Back out + one cold relaunch before refusing.
    if obs.get("place") == "dump_dead" or obs.get("dump_ok") is False:
        heal_actions: list[str] = []
        for _ in range(3):
            atom_back(instance)
            heal_actions.append("back")
            time.sleep(0.6)
        obs = observe(instance, root=root, traj_id=traj_id, step=0, tag="heal_dump_back")
        if obs.get("place") == "dump_dead" or obs.get("dump_ok") is False:
            adb(
                instance,
                ["shell", "am", "force-stop", "ar.tvplayer.tv"],
                timeout=20,
            )
            time.sleep(1.5)
            adb(
                instance,
                ["shell", "am", "start", "-n", "ar.tvplayer.tv/.ui.MainActivity"],
                timeout=20,
            )
            heal_actions.append("force_stop_relaunch")
            time.sleep(6.0)
            # Auto-resume into slate/player — Back until rail chrome returns.
            for _ in range(4):
                atom_back(instance)
                heal_actions.append("back_after_relaunch")
                time.sleep(0.55)
            obs = observe(
                instance, root=root, traj_id=traj_id, step=0, tag="heal_dump_relaunch"
            )
        _append(
            {
                "kind": "dump_dead_heal",
                "traj_id": traj_id,
                "route_id": route_id,
                "actions": heal_actions,
                "place_after": obs.get("place"),
                "dump_ok_after": obs.get("dump_ok"),
                "texts_head": obs.get("texts_head"),
                "utc": _now(),
            },
            root,
        )
    if obs.get("place") == "dump_dead" or obs.get("dump_ok") is False:
        summary = {
            "ok": False,
            "traj_id": traj_id,
            "route_id": route_id,
            "error": "dump_dead",
            "dump_ok": False,
            "dump_reason": obs.get("dump_reason"),
            "place": obs.get("place"),
            "lesson": (
                "uiautomator dump dead at route start after BACK/relaunch heal "
                "— refused nav hunt."
            ),
            "atoms": [],
        }
        _append({"kind": "traj_end", **summary, "utc": _now()}, root)
        return summary

    # Only short-circuit when already inside *this route's* parent with the child
    # on-screen. News must not quick-pick under US SPORTS (poisoned CNN/FOX path).
    route_parent = str(route.get("parent") or PARENT_US_SPORTS).strip() or PARENT_US_SPORTS
    if (
        open_player
        and child
        and obs.get("place") not in player_places
        and _section_open_confirmed(list(obs.get("texts") or []), route_parent)
    ):
        open_atom = next((a for a in atoms if a.get("op") == "open_row"), {}) or {}
        quick = atom_open_row(
            instance,
            obs,
            match=str(open_atom.get("match") or child),
            prefer=list(open_atom.get("prefer") or route.get("prefer") or [child]),
            reject=list(open_atom.get("reject") or route.get("reject") or REJECT_NATIONAL_LINEAR),
            avoid_substr=list(open_atom.get("avoid_substr") or route.get("avoid_substr") or []),
            root=root,
            traj_id=traj_id,
            step=1,
            visible_only=True,
            require_sports_parent=_norm_parent_label(route_parent) == "US SPORTS",
        )
        if quick.get("ok") and quick.get("chosen"):
            state["open_row_chose"] = quick["chosen"]
            opened = atom_double_open_channel(
                instance, obs, match=str(quick["chosen"])
            )
            after = observe(instance, root=root, traj_id=traj_id, step=2, tag="post_pick_visible")
            steps_out.append(
                {
                    "kind": "atom",
                    "traj_id": traj_id,
                    "route_id": route_id,
                    "step": 1,
                    "op": "pick_visible_child",
                    "place_before": obs["place"],
                    "place_after": after["place"],
                    "ok": after["place"] in player_places,
                    "chosen": quick.get("chosen"),
                    "open": {
                        k: opened.get(k)
                        for k in ("ok", "xy", "fullscreen_punch", "fallback", "error")
                        if opened.get(k) is not None
                    },
                    "lesson": (
                        f"Child '{quick.get('chosen')}' already on guide — double-tap for fullscreen. "
                        "Skipped parent walk."
                    ),
                    "utc": _now(),
                }
            )
            _append(steps_out[-1], root)
            if after["place"] not in player_places:
                rem = atom_rematchimize(instance, match=str(quick["chosen"]))
                after = observe(instance, root=root, traj_id=traj_id, step=3, tag="post_rematchimize")
                steps_out.append(
                    {
                        "kind": "atom",
                        "traj_id": traj_id,
                        "route_id": route_id,
                        "step": 2,
                        "op": "rematchimize",
                        "place_after": after["place"],
                        "ok": after["place"] in player_places,
                        "lesson": rem.get("lesson"),
                        "utc": _now(),
                    }
                )
                _append(steps_out[-1], root)
            if after["place"] in player_places:
                atoms = []  # short-circuit full route
                obs = after
            else:
                steps_out.clear()
                # Fall through to full route — visible pick did not stick.
                obs = observe(instance, root=root, traj_id=traj_id, step=0, tag="restart_after_pick")

    for i, atom in enumerate(atoms, start=1):
        op = str(atom.get("op"))
        # Re-observe before every atom (stale dump = wrong tap).
        obs = observe(instance, root=root, traj_id=traj_id, step=i, tag=f"pre_{op}")
        result = run_atom(
            op, instance, obs, atom, root=root, traj_id=traj_id, step=i, state=state
        )
        time.sleep(0.3)
        after = observe(instance, root=root, traj_id=traj_id, step=i, tag=f"post_{op}")
        row = {
            "kind": "atom",
            "traj_id": traj_id,
            "route_id": route_id,
            "step": i,
            "op": op,
            "params": {k: v for k, v in atom.items() if k != "op"},
            "place_before": obs["place"],
            "place_after": after["place"],
            "texts_before": obs["texts_head"],
            "texts_after": after["texts_head"],
            "frame_before": obs["frame"],
            "frame_after": after["frame"],
            "xml_before": obs["xml"],
            "xml_after": after["xml"],
            "dump_ok_before": obs.get("dump_ok"),
            "dump_ok_after": after.get("dump_ok"),
            "dump_reason_before": obs.get("dump_reason"),
            "dump_reason_after": after.get("dump_reason"),
            "result": {k: v for k, v in result.items() if k != "tap"},
            "ok": bool(result.get("ok")),
            "lesson": result.get("lesson"),
            "utc": _now(),
        }
        # Parent assert: open_section must leave us on route.parent, never a reject_group.
        if op == "open_section" and result.get("ok") and not atom.get("optional"):
            want = str(
                atom.get("section") or route.get("parent") or route_parent or ""
            ).strip()
            after_texts = list(after.get("texts") or [])
            parent_err: str | None = None
            parent_lesson: str | None = None
            if want and not _section_open_confirmed(after_texts, want):
                parent_err = "wrong_parent_after_open_section"
                parent_lesson = (
                    f"open_section claimed ok but dump is not inside {want} — "
                    "refusing to pick a child under the wrong parent."
                )
            else:
                for rg in list(route.get("reject_groups") or []):
                    rg_s = str(rg).strip()
                    if not rg_s or _norm_parent_label(rg_s) == _norm_parent_label(want):
                        continue
                    if _section_open_confirmed(after_texts, rg_s) and not _section_open_confirmed(
                        after_texts, want
                    ):
                        parent_err = f"reject_parent_open:{rg_s}"
                        parent_lesson = (
                            f"Landed in reject parent {rg_s}; need {want}. "
                            "Shortcut/group must not steer here."
                        )
                        break
            if parent_err:
                result = {
                    **result,
                    "ok": False,
                    "error": parent_err,
                    "lesson": parent_lesson,
                }
                row["ok"] = False
                row["error"] = parent_err
                row["lesson"] = parent_lesson
                row["result"] = {k: v for k, v in result.items() if k != "tap"}

        _append(row, root)
        steps_out.append(row)
        if after.get("place") == "dump_dead" or after.get("dump_ok") is False:
            # Fullscreen player often blanks uiautomator — after a successful open
            # that is the win condition, not a hunt failure.
            if op in {"keyevent_open", "double_open_channel", "rematchimize"} and result.get(
                "ok"
            ):
                row["ok"] = True
                row["place_after"] = "player_or_blank"
                row["dump_dead_after_open"] = True
                row["lesson"] = (
                    (row.get("lesson") or result.get("lesson") or "")
                    + " dump_dead after open ≈ fullscreen player (accepted)."
                )
                obs = after
                continue
            # Mid-route slate/WebView blank — BACK heal + one retry for guide atoms.
            if op in {"ensure_guide", "tap_all_channels", "open_section", "tap_left_nav"}:
                for _ in range(3):
                    atom_back(instance)
                    time.sleep(0.55)
                healed = observe(
                    instance,
                    root=root,
                    traj_id=traj_id,
                    step=i + 40,
                    tag=f"heal_dump_{op}",
                )
                heal_row = {
                    "kind": "dump_dead_mid_heal",
                    "traj_id": traj_id,
                    "route_id": route_id,
                    "step": i + 40,
                    "after_op": op,
                    "place_after": healed.get("place"),
                    "dump_ok_after": healed.get("dump_ok"),
                    "texts_head": healed.get("texts_head"),
                    "utc": _now(),
                }
                _append(heal_row, root)
                steps_out.append(heal_row)
                if healed.get("dump_ok") is not False and healed.get("place") != "dump_dead":
                    retry = run_atom(
                        op,
                        instance,
                        healed,
                        atom,
                        root=root,
                        traj_id=traj_id,
                        step=i + 41,
                        state=state,
                    )
                    time.sleep(0.3)
                    after2 = observe(
                        instance,
                        root=root,
                        traj_id=traj_id,
                        step=i + 41,
                        tag=f"retry_after_dump_heal_{op}",
                    )
                    retry_row = {
                        "kind": "atom",
                        "traj_id": traj_id,
                        "route_id": route_id,
                        "step": i + 41,
                        "op": op,
                        "retry_after_dump_heal": True,
                        "place_before": healed.get("place"),
                        "place_after": after2.get("place"),
                        "result": {k: v for k, v in retry.items() if k != "tap"},
                        "ok": bool(retry.get("ok")),
                        "lesson": retry.get("lesson"),
                        "utc": _now(),
                    }
                    _append(retry_row, root)
                    steps_out.append(retry_row)
                    if retry.get("ok") and after2.get("place") != "dump_dead":
                        obs = after2
                        continue
            ok = False
            row["ok"] = False
            row["error"] = "dump_dead"
            break
        if not result.get("ok"):
            # open_row scored a child but tap missed — keep going to keyevent_open /
            # fullscreen punch with the chosen label (beachball: don't strand on grid).
            if (
                op == "open_row"
                and result.get("chosen")
                and state.get("open_row_chose")
            ):
                row["soft_continue"] = True
                row["lesson"] = (
                    (row.get("lesson") or result.get("lesson") or "")
                    + " Soft-continue to double-open with chosen row."
                )
                obs = after
                continue
            # One coach recovery on nav failure, then retry the same atom once.
            obs = after
            coached = _maybe_coach("nav_atom_fail", step_n=i + 50) if coach_budget else None
            if coached and (coached.get("applied") or {}).get("ok"):
                retry = run_atom(
                    op, instance, obs, atom, root=root, traj_id=traj_id, step=i + 51, state=state
                )
                time.sleep(0.3)
                after = observe(
                    instance, root=root, traj_id=traj_id, step=i + 51, tag=f"retry_{op}"
                )
                retry_row = {
                    "kind": "atom",
                    "traj_id": traj_id,
                    "route_id": route_id,
                    "step": i + 51,
                    "op": op,
                    "retry_after_coach": True,
                    "place_after": after["place"],
                    "result": {k: v for k, v in retry.items() if k != "tap"},
                    "ok": bool(retry.get("ok")),
                    "lesson": retry.get("lesson"),
                    "utc": _now(),
                }
                _append(retry_row, root)
                steps_out.append(retry_row)
                if retry.get("ok"):
                    obs = after
                    continue
            ok = False
            break
        obs = after

    final_place = (steps_out[-1]["place_after"] if steps_out else obs["place"])
    accept = list(
        route.get("accept_place")
        or ["player", "player_or_blank", "player_chrome", "player_fullscreen"]
    )
    # Never treat tiny-preview guide as success even if an old route JSON listed it.
    accept = [p for p in accept if p not in {"section_grid", "guide", "guide_rail", "guide_like"}]
    if not accept:
        accept = ["player", "player_or_blank", "player_chrome", "player_fullscreen"]
    chosen_label = state.get("open_row_chose") or state.get("search_channels_chose") or child
    # Still on guide after open_row = not fullscreen. Double-tap chosen row, then rematchimize.
    after = obs
    if ok and open_player and final_place not in player_places:
        for retry in range(2):
            punch = atom_double_open_channel(
                instance,
                after,
                match=str(chosen_label) if chosen_label else None,
            )
            after = observe(
                instance, root=root, traj_id=traj_id, step=100 + retry, tag=f"fullscreen_punch_{retry}"
            )
            final_place = after["place"]
            steps_out.append(
                {
                    "kind": "atom",
                    "traj_id": traj_id,
                    "route_id": route_id,
                    "step": 100 + retry,
                    "op": "fullscreen_punch",
                    "place_after": final_place,
                    "ok": final_place in player_places,
                    "match": chosen_label,
                    "punch": {
                        k: punch.get(k)
                        for k in ("ok", "xy", "fallback", "error")
                        if punch.get(k) is not None
                    },
                    "lesson": (
                        "Still on guide/preview — double-tap chosen row for fullscreen "
                        f"(match={chosen_label})."
                    ),
                    "utc": _now(),
                }
            )
            _append(steps_out[-1], root)
            if final_place in player_places:
                break
        if final_place not in player_places:
            rem = atom_rematchimize(
                instance, match=str(chosen_label) if chosen_label else None
            )
            after = observe(instance, root=root, traj_id=traj_id, step=110, tag="rematchimize_retry")
            final_place = after["place"]
            steps_out.append(
                {
                    "kind": "atom",
                    "traj_id": traj_id,
                    "route_id": route_id,
                    "step": 110,
                    "op": "rematchimize",
                    "place_after": final_place,
                    "ok": final_place in player_places,
                    "lesson": rem.get("lesson"),
                    "utc": _now(),
                }
            )
            _append(steps_out[-1], root)
    if ok and open_player:
        # Hard gate: guide/section_grid is never a successful capture open.
        if final_place in {"section_grid", "guide", "guide_rail", "guide_like"}:
            ok = False
        elif final_place in {"dump_dead", "unknown", ""} and state.get("open_row_chose"):
            # Fullscreen often returns an empty hierarchy — same as seat_agent
            # SILENT_PLACES. Child already chosen + open punched → accept.
            ok = True
            final_place = final_place or "dump_dead"
        elif final_place not in accept and final_place not in player_places:
            ok = False
        else:
            ok = final_place in accept or final_place in player_places

    shortcut = None
    if ok and save_as:
        chosen = None
        for s in reversed(steps_out):
            if s.get("op") == "open_row":
                chosen = (s.get("result") or {}).get("chosen")
                break
        meta = shortcut_meta_from_route(route)
        parent = meta["group"]
        kind = meta["kind"]
        # Refuse to stamp a reject parent (the old sports hardcode poisoned CNN/FOX).
        reject_norms = {
            _norm_parent_label(str(g)) for g in (route.get("reject_groups") or []) if str(g).strip()
        }
        if _norm_parent_label(parent) in reject_norms:
            shortcut = {
                "ok": False,
                "error": "refuse_save_reject_parent",
                "group": parent,
                "route_id": route_id,
                "lesson": (
                    f"Refused save_as={save_as}: parent {parent} is in reject_groups "
                    f"for {route_id}."
                ),
            }
        else:
            child_title = str(chosen or route.get("child") or route_id)
            shortcut = save_shortcut(
                shortcut_id=save_as,
                search_query="",
                channel_title=child_title,
                group=parent,
                kind=kind,
                notes=f"route={route_id} feed={route.get('feed')} parent={parent} traj={traj_id}",
                root=root,
            )
            # Stamp method as section route for learners — group/kind always from route.
            data = load_shortcuts(root)
            if save_as in data["shortcuts"]:
                data["shortcuts"][save_as]["group"] = parent
                data["shortcuts"][save_as]["kind"] = kind
                data["shortcuts"][save_as]["open"] = {
                    "method": "section_route",
                    "route_id": route_id,
                    "section": parent,
                    "reject": list(REJECT_NATIONAL_LINEAR),
                }
                data["shortcuts"][save_as]["feed"] = route.get("feed")
                data["shortcuts"][save_as]["deprecated"] = False
                save_shortcuts(data, root)

    summary = {
        "ok": ok,
        "traj_id": traj_id,
        "route_id": route_id,
        "goal": route.get("goal"),
        "feed": route.get("feed"),
        "instance_id": instance_id,
        "final_place": final_place,
        "steps": len(steps_out),
        "atoms": steps_out,
        "vision_coach": coach_trace,
        "shortcut": shortcut,
        "work_dir": str(root / "work" / "streamers_nav" / traj_id),
        "log": str(log_path(root)),
        "lesson": route.get("why"),
    }
    _append(
        {
            "kind": "traj_end",
            **{k: v for k, v in summary.items() if k not in {"atoms", "vision_coach"}},
            "vision_coach_n": len(coach_trace),
            "utc": _now(),
        },
        root,
    )
    write_atlas(root)
    return summary


def flag_bad_shortcuts(root: Path | None = None) -> dict[str, Any]:
    """Deprecate MAX SPORTS traps; repair section_route shortcuts whose group ≠ route.parent."""
    root = ensure_data_layout(root)
    data = load_shortcuts(root)
    routes = (load_routes(root).get("routes") or {})
    changed = []
    repaired: list[dict[str, Any]] = []
    for sid, row in list((data.get("shortcuts") or {}).items()):
        title = f"{row.get('channel_title')} {row.get('group')}".lower()
        if "max sports" in title or sid.upper() in {"ESPN_MAX"}:
            row["deprecated"] = True
            row["feed"] = "max_sports"
            row["reject_for"] = ["national_linear", "national_ads_corpus"]
            row["notes"] = (
                (row.get("notes") or "")
                + " | NEGATIVE EXAMPLE: Max Sports pack — wrong commercials for national linear. Use ESPN_US section route."
            ).strip(" |")
            data["shortcuts"][sid] = row
            changed.append(sid)
            continue
        open_meta = row.get("open") if isinstance(row.get("open"), dict) else {}
        rid = str(open_meta.get("route_id") or "").strip().upper()
        if not rid and str(sid).upper() in routes:
            rid = str(sid).upper()
        method = str(open_meta.get("method") or "")
        if not rid:
            continue
        if method and method != "section_route" and not open_meta.get("route_id"):
            continue
        route = routes.get(rid)
        if not route or not route.get("parent"):
            continue
        meta = shortcut_meta_from_route(route)
        want_group = meta["group"]
        want_kind = meta["kind"]
        cur_group = str(row.get("group") or "")
        cur_kind = str(row.get("kind") or "")
        cur_section = str(open_meta.get("section") or "")
        group_mismatch = _norm_parent_label(cur_group) != _norm_parent_label(want_group)
        kind_mismatch = cur_kind != want_kind
        section_mismatch = method != "section_route" or _norm_parent_label(
            cur_section
        ) != _norm_parent_label(want_group)
        if not (group_mismatch or kind_mismatch or section_mismatch):
            continue
        prev = {"group": cur_group, "kind": cur_kind, "section": cur_section or None}
        row["group"] = want_group
        row["kind"] = want_kind
        row["feed"] = route.get("feed")
        open_block = dict(open_meta) if open_meta else {}
        open_block["method"] = "section_route"
        open_block["route_id"] = rid
        open_block["section"] = want_group
        open_block.setdefault("reject", list(REJECT_NATIONAL_LINEAR))
        row["open"] = open_block
        note = f" | repaired parent {cur_group or '?'}→{want_group} from route {rid}"
        if note.strip(" |") not in str(row.get("notes") or ""):
            row["notes"] = ((row.get("notes") or "") + note).strip(" |")
        data["shortcuts"][sid] = row
        repaired.append(
            {
                "id": sid,
                "route_id": rid,
                "previous": prev,
                "group": want_group,
                "kind": want_kind,
            }
        )
    # Policy for learners
    pol = data.setdefault("policy", {})
    pol["linear_channels"] = (
        "Section-first: All channels → route.parent (US SPORTS / US NEWS / …) → child row. "
        "Shortcut group MUST equal route.parent — never hardcode US SPORTS SECTION for news. "
        "Never use MAX SPORTS ESPN for national-ad corpus."
    )
    pol["events"] = "Search team/show → Channels card (NFL 01…) → keyevent 23."
    pol["avoid"] = list(
        dict.fromkeys(
            list(pol.get("avoid") or [])
            + [
                "MAX SPORTS ESPN for national commercials",
                "Search-first for linear ESPN/FOX Sports nets",
                "Fixed x,y taps from an old dump",
                "Stamping sports_linear / US SPORTS SECTION on news routes",
            ]
        )
    )
    save_shortcuts(data, root)
    return {
        "ok": True,
        "flagged": changed,
        "repaired": repaired,
        "repaired_n": len(repaired),
    }


def write_atlas(root: Path | None = None) -> Path:
    """Human + model readable board of places, routes, recent lessons."""
    root = ensure_data_layout(root)
    path = atlas_path(root)
    routes = load_routes(root)
    recent: list[dict[str, Any]] = []
    log = log_path(root)
    if log.is_file():
        lines = log.read_text(encoding="utf-8").splitlines()[-80:]
        for line in lines:
            try:
                recent.append(json.loads(line))
            except json.JSONDecodeError:
                pass

    lines = [
        "# Streamers nav atlas (learning)",
        "",
        f"Updated `{_now()}`",
        "",
        "## How the open model should think",
        "",
        "1. **Observe** — fresh dump + still; classify `place` **and current parent** (or none).",
        "2. **Act** — one atom only (tap text from *this* dump, or keyevent 23/4).",
        "3. **Re-observe** — log `place_before → atom → place_after` + lesson.",
        "4. **Routes** — section-first for linear; search for events.",
        "5. **Reject** — MAX SPORTS / AMZN empty slots when goal is national US ads.",
        "",
        "## Cold start (proven)",
        "",
        "- Soft reopen (Home → am start) and hard force-close (am force-stop → am start)",
        "  **both resume the last tuned channel/event** (often LIVE EVENT / player slate).",
        "- Neither opens All channels or the target parent cold.",
        "- Hard kill: first dump may be `dump_dead` — wait/heal; do not swipe-hunt.",
        "- **First move:** see what parent we are in (rail/grid header/children). "
        "If `player` / event-slate / wrong parent / no parent → leave via Back/`ensure_guide` "
        "before `open_section`.",
        "- **Search ban:** never open named linears via Search (unordered / wrong stream). "
        "Accidental `search_ui` → Back only. Blind tap_xy near top/mid can hit Search — do not.",
        "",
        "## Places",
        "",
        "| Place | Meaning |",
        "|---|---|",
        "| `guide_rail` | All channels / Favorites / SECTION list |",
        "| `section_grid` | Inside a SECTION; channel rows |",
        "| `search_ui` | Search results tabs |",
        "| `player` | Tuned picture + chrome (incl. last-channel resume) |",
        "| `dump_dead` | A11y dump failed — heal, do not swipe |",
        "| `login` / `streamers_welcome` | Need Salvation |",
        "| `bluestacks_home` | Outside Streamers |",
        "",
        "## Routes",
        "",
        "| Id | Feed | Deprecated | Why |",
        "|---|---|---|---|",
    ]
    for rid, r in (routes.get("routes") or {}).items():
        lines.append(
            f"| `{rid}` | {r.get('feed')} | {r.get('deprecated') or r.get('reject') or False} | {r.get('why')} |"
        )
    lines.extend(["", "## Recent atom lessons", ""])
    for row in recent:
        if row.get("kind") != "atom":
            continue
        lines.append(
            f"- `{row.get('traj_id')}` step {row.get('step')} "
            f"**{row.get('place_before')}** → `{row.get('op')}` → **{row.get('place_after')}** "
            f"— {row.get('lesson')}"
        )
    lines.extend(
        [
            "",
            "## Commands",
            "",
            "```powershell",
            "python -m tools.windows_lab nav routes",
            "python -m tools.windows_lab nav teach --route ESPN_US --save-as ESPN_US",
            "python -m tools.windows_lab nav atlas",
            "```",
            "",
            f"Trajectories: `{log_path(root)}`",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Atomic Streamers nav (learning trajectories)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("routes", help="List routes + ensure defaults")
    t = sub.add_parser("teach", help="Run a route; log frames/dumps/lessons")
    t.add_argument("--route", required=True)
    t.add_argument("--instance", default=DEFAULT_INSTANCE)
    t.add_argument("--save-as", default=None)
    t.add_argument("--no-open", action="store_true", help="Stop before keyevent 23")
    sub.add_parser("atlas", help="Rewrite NAV_ATLAS.md")
    sub.add_parser("flag-bad", help="Deprecate MAX SPORTS shortcuts as negatives")
    c = sub.add_parser("classify", help="Classify current place on an instance")
    c.add_argument("--instance", default=DEFAULT_INSTANCE)

    args = p.parse_args(argv)
    if args.cmd == "routes":
        data = load_routes()
        print(json.dumps(data, indent=2))
        return 0
    if args.cmd == "flag-bad":
        print(json.dumps(flag_bad_shortcuts(), indent=2))
        write_atlas()
        return 0
    if args.cmd == "atlas":
        path = write_atlas()
        print(json.dumps({"ok": True, "atlas": str(path)}, indent=2))
        return 0
    if args.cmd == "classify":
        root = ensure_data_layout()
        inst = _ensure_instance(args.instance, root)
        obs = observe(inst, root=root, traj_id="classify", step=0, tag="now")
        print(
            json.dumps(
                {
                    "place": obs["place"],
                    "place_meta": obs["place_meta"],
                    "texts_head": obs["texts_head"],
                    "frame": obs["frame"],
                },
                indent=2,
            )
        )
        return 0
    if args.cmd == "teach":
        report = run_route(
            args.route,
            instance_id=args.instance,
            open_player=not args.no_open,
            save_as=args.save_as,
        )
        # Compact stdout for chat; full atoms on disk
        slim = {k: v for k, v in report.items() if k != "atoms"}
        slim["atom_ops"] = [
            {
                "step": a["step"],
                "op": a["op"],
                "place_before": a["place_before"],
                "place_after": a["place_after"],
                "ok": a["ok"],
                "lesson": a.get("lesson"),
                "chosen": (a.get("result") or {}).get("chosen"),
            }
            for a in report.get("atoms") or []
        ]
        print(json.dumps(slim, indent=2, default=str))
        return 0 if report.get("ok") else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
