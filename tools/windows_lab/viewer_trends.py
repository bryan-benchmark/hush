"""Viewer-trends research layer for Checkpoint A.

TVMaze / listings only answer *what airs*. This module answers *how many people
typically watch* — a local trends DB (expected US viewers, millions) that can
be enriched from the internet on schedule_builder revise.

Not Nielsen live API (paywalled). Sources we do use:
  - Curated baseline (public season averages / daypart norms)
  - Optional HTTP enrich from ESPN Press Room / cached research JSON
  - indexes/viewer_trends.json written every revise for audit
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .coverage_farm import indexes_dir

USER_AGENT = "ohush-viewer-trends/1.0"

# Expected US audience (millions). Prefer title needles; then channel daypart.
# Updated from public 2025–2026 season reporting where noted.
SEED_TITLE_TRENDS: list[dict[str, Any]] = [
    {
        "needles": ("monday night football", "mnf", "thursday night football", "sunday night football"),
        "expected_viewers_m": 19.0,
        "band": "live_nfl",
        "source": "espn_press_2026_mnf_avg_19m_wk9",
        "note": "MNF avg ~19M through 2026 Wk9 (Nielsen Big Data+Panel via ESPN).",
    },
    {
        "needles": (
            "nfl football",
            "nfl game",
            "nfl on ",
            "nfl thanksgiving",
            "thanksgiving nfl",
        ),
        "expected_viewers_m": 18.0,
        "band": "live_nfl",
        "source": "sports_media_watch_2026_nfl_window_18_3m",
        "note": "NFL windows ~18.3M through 2026 Wk9.",
    },
    {
        "needles": ("monday night countdown",),
        "expected_viewers_m": 1.6,
        "band": "sports_studio",
        "source": "espn_press_2026_countdown_1_6m",
    },
    {
        "needles": ("nfl live", "sportscenter", "pardon the interruption", "first take", "get up"),
        "expected_viewers_m": 0.45,
        "band": "sports_studio",
        "source": "studio_daypart_norm",
    },
    {
        "needles": (
            "thanksgiving day parade",
            "macy's thanksgiving",
            "macys thanksgiving",
        ),
        "expected_viewers_m": 20.0,
        "band": "daytime_tv",
        "source": "parade_appointment_norm",
        "note": "Macy's Thanksgiving Day Parade, national appointment.",
    },
    {
        "needles": ("super bowl",),
        "expected_viewers_m": 120.0,
        "band": "live_nfl",
        "source": "super_bowl_norm",
    },
    {
        "needles": ("nba finals", "stanley cup", "world series"),
        "expected_viewers_m": 12.0,
        "band": "live_nba_nhl_mlb",
        "source": "championship_norm",
    },
    {
        "needles": ("nba", "nhl", "mlb "),
        "expected_viewers_m": 2.5,
        "band": "live_nba_nhl_mlb",
        "source": "national_game_norm",
    },
    {
        "needles": ("the voice", "american idol", "dancing with the stars", "america's got talent"),
        "expected_viewers_m": 5.5,
        "band": "live_competition",
        "source": "live_competition_norm",
    },
    {
        "needles": ("bachelor", "bachelorette", "survivor", "amazing race"),
        "expected_viewers_m": 3.5,
        "band": "appointment_reality",
        "source": "appointment_reality_norm",
    },
    {
        "needles": ("60 minutes", "world news tonight", "nightly news", "evening news"),
        "expected_viewers_m": 6.0,
        "band": "news_cable",
        "source": "network_news_norm",
    },
    {
        "needles": ("anderson cooper", "the arena with kasie", "newsnight", "fox news", "special report"),
        "expected_viewers_m": 1.8,
        "band": "news_cable",
        "source": "cable_news_primetime_norm",
    },
    {
        "needles": ("jimmy kimmel", "late show", "tonight show", "saturday night live", "snl"),
        "expected_viewers_m": 2.2,
        "band": "primetime_network",
        "source": "late_night_norm",
    },
]

# Channel + rough daypart when title doesn't match.
SEED_CHANNEL_DAYPART: list[dict[str, Any]] = [
    {"channel_ids": ("ESPN_US", "ESPN2_US"), "hours": range(20, 24), "expected_viewers_m": 4.0, "note": "ESPN primetime"},
    {"channel_ids": ("ESPN_US", "ESPN2_US"), "hours": range(0, 20), "expected_viewers_m": 0.5, "note": "ESPN daytime/studio"},
    {"channel_ids": ("CNN_US", "FOX_NEWS_US", "MSNBC_US"), "hours": range(17, 23), "expected_viewers_m": 1.5, "note": "cable news evening"},
    {"channel_ids": ("CNN_US", "FOX_NEWS_US", "MSNBC_US"), "hours": range(0, 17), "expected_viewers_m": 0.7, "note": "cable news daytime"},
    {
        "channel_ids": (
            "CBS_LOCAL_FLAGSHIP",
            "NBC_LOCAL_FLAGSHIP",
            "ABC_LOCAL_FLAGSHIP",
            "FOX_LOCAL_FLAGSHIP",
        ),
        "hours": range(20, 23),
        "expected_viewers_m": 4.0,
        "note": "network primetime",
    },
    {
        "channel_ids": (
            "CBS_LOCAL_FLAGSHIP",
            "NBC_LOCAL_FLAGSHIP",
            "ABC_LOCAL_FLAGSHIP",
            "FOX_LOCAL_FLAGSHIP",
        ),
        "hours": range(18, 20),
        "expected_viewers_m": 5.0,
        "note": "evening news hour",
    },
    {
        "channel_ids": (
            "CBS_LOCAL_FLAGSHIP",
            "NBC_LOCAL_FLAGSHIP",
            "ABC_LOCAL_FLAGSHIP",
            "FOX_LOCAL_FLAGSHIP",
        ),
        "hours": range(0, 18),
        "expected_viewers_m": 1.2,
        "note": "network daytime",
    },
]


def trends_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / "viewer_trends.json"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _with_seed_titles(data: dict[str, Any]) -> dict[str, Any]:
    """New seed needles apply even when viewer_trends.json was written earlier."""
    rows = [dict(r) for r in (data.get("title_trends") or [])]
    have = {tuple(str(n).lower() for n in (r.get("needles") or ())) for r in rows}
    for seed in SEED_TITLE_TRENDS:
        key = tuple(str(n).lower() for n in seed["needles"])
        if key not in have:
            rows.append(dict(seed))
            have.add(key)
    out = dict(data)
    out["title_trends"] = rows
    return out


def load_trends(root: Path | None = None) -> dict[str, Any]:
    path = trends_path(root)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("title_trends"):
                return _with_seed_titles(data)
        except Exception:
            pass
    return _with_seed_titles(
        {
            "version": 1,
            "title_trends": list(SEED_TITLE_TRENDS),
            "channel_daypart": [
                {
                    **{k: v for k, v in row.items() if k != "hours"},
                    "hours": list(row["hours"]),
                }
                for row in SEED_CHANNEL_DAYPART
            ],
            "source": "seed",
        }
    )


def save_trends(data: dict[str, Any], *, root: Path | None = None) -> Path:
    root = ensure_data_layout(root)
    path = trends_path(root)
    data = dict(data)
    data["saved_utc"] = _now_utc().isoformat()
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    return path


def match_expected_viewers(
    *,
    title: str,
    channel_id: str,
    start_et_hour: int | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Return expected_viewers_m + provenance for a session."""
    trends = load_trends(root)
    blob = f"{title or ''} {channel_id or ''}".lower()
    for row in trends.get("title_trends") or SEED_TITLE_TRENDS:
        needles = tuple(row.get("needles") or ())
        if any(n in blob for n in needles):
            return {
                "expected_viewers_m": float(row.get("expected_viewers_m") or 0),
                "match": "title",
                "matched_needle": next(n for n in needles if n in blob),
                "source": row.get("source"),
                "note": row.get("note"),
                "band_hint": row.get("band"),
            }
    cid = str(channel_id or "").upper()
    hour = int(start_et_hour) if start_et_hour is not None else 12
    for row in trends.get("channel_daypart") or []:
        ids = {str(x).upper() for x in (row.get("channel_ids") or [])}
        hours = set(int(h) for h in (row.get("hours") or []))
        if cid in ids and hour in hours:
            return {
                "expected_viewers_m": float(row.get("expected_viewers_m") or 0),
                "match": "channel_daypart",
                "source": "channel_daypart",
                "note": row.get("note"),
            }
    # Fallback tiny fill so unknown still sorts last, not equal.
    return {
        "expected_viewers_m": 0.15,
        "match": "fallback",
        "source": "unknown_low",
        "note": "no trends hit",
    }


def research_enrich(*, root: Path | None = None, timeout: float = 12.0) -> dict[str, Any]:
    """Pull public press copy and refresh MNF / NFL numbers when possible.

    Best-effort: never fails the schedule build. Writes viewer_trends.json.
    """
    root = ensure_data_layout(root)
    base = load_trends(root)
    title_trends = [dict(r) for r in (base.get("title_trends") or SEED_TITLE_TRENDS)]
    notes: list[str] = []
    fetched: list[dict[str, Any]] = []

    urls = (
        "https://espnpressroom.com/press-release/espns-monday-night-football-on-pace-for-most-watched-season-in-espn-era/",
    )
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                text = resp.read().decode("utf-8", errors="replace")
            # "averaging 19M viewers" / "19.0 million"
            m = re.search(
                r"averaging\s+(\d+(?:\.\d+)?)\s*M?\s*viewers",
                text,
                flags=re.I,
            )
            if not m:
                m = re.search(
                    r"(\d+(?:\.\d+)?)\s+million\s+viewers",
                    text,
                    flags=re.I,
                )
            if m:
                viewers = float(m.group(1))
                # If page said "19 million" without decimal in first pattern with M
                if viewers > 100:  # unlikely raw
                    viewers = viewers / 1.0
                for row in title_trends:
                    needles = tuple(row.get("needles") or ())
                    if "monday night football" in needles or "mnf" in needles:
                        row["expected_viewers_m"] = viewers
                        row["source"] = f"web_enrich:{url}"
                        row["note"] = f"Enriched {viewers}M from ESPN Press Room"
                        row["enriched_utc"] = _now_utc().isoformat()
                notes.append(f"mnf→{viewers}M from {url}")
                fetched.append({"url": url, "ok": True, "viewers_m": viewers})
            else:
                fetched.append({"url": url, "ok": True, "viewers_m": None})
                notes.append(f"no_number:{url}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            fetched.append({"url": url, "ok": False, "error": str(exc)})
            notes.append(f"fetch_fail:{exc}")

    out = {
        "version": 1,
        "researched_utc": _now_utc().isoformat(),
        "title_trends": title_trends,
        "channel_daypart": [
            {
                **{k: v for k, v in row.items() if k != "hours"},
                "hours": list(row["hours"]) if not isinstance(row.get("hours"), list) else row["hours"],
            }
            for row in SEED_CHANNEL_DAYPART
        ],
        "source": "seed+web" if any(f.get("viewers_m") for f in fetched) else "seed",
        "web_fetches": fetched,
        "notes": notes,
        "lesson": (
            "Trends DB = expected audience millions. Listings = what airs. "
            "Checkpoint A must multiply both; schedule alone is not research."
        ),
    }
    path = save_trends(out, root=root)
    out["path"] = str(path)
    out["ok"] = True
    return out
