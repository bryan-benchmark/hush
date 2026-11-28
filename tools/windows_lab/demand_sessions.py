"""Checkpoint A — ranked valuable *sessions* for the next 12–48h.

Top-down:
  1. RESEARCH — viewer trends (expected US millions)
  2. DISCOVER — TVMaze + major programs + live windows
  3. SESSIONIZE — channel + start/end + event (openability stamped)
  4. SLOT LADDERS — every 30m: top 10 by published audience
  5. FILL — thin slots get always-on openable news/sports
  6. DUAL PACK — best 2 distinct channels for K=2 streams

Capacity/select (B/C) packs from now_slot / dual_pack.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ensure_data_layout
from .coverage_farm import indexes_dir

ET = ZoneInfo("America/New_York")

DEFAULT_HORIZON_HOURS = 48
DEFAULT_TOP_N = 10
DEFAULT_SLOT_MINUTES = 30

# Network / title needles → openable channel_id on Streamers.
_NETWORK_TO_CHANNEL: list[tuple[tuple[str, ...], str, str]] = [
    (("espn2",), "ESPN2_US", "live_nba_nhl_mlb"),
    (("espn",), "ESPN_US", "live_nba_nhl_mlb"),
    (("nfl network", "nfln"), "NFL_NETWORK", "live_nfl"),
    (("fox news",), "FOX_NEWS_US", "news_cable"),
    (("cnn",), "CNN_US", "news_cable"),
    (("msnbc",), "MSNBC_US", "news_cable"),
    (("tnt",), "TNT_US", "live_nba_nhl_mlb"),
    (("tbs",), "TBS_US", "primetime_network"),
    (("cbs",), "CBS_LOCAL_FLAGSHIP", "primetime_network"),
    (("nbc",), "NBC_LOCAL_FLAGSHIP", "primetime_network"),
    (("abc",), "ABC_LOCAL_FLAGSHIP", "primetime_network"),
    (("fox",), "FOX_LOCAL_FLAGSHIP", "primetime_network"),
    (("cw", "the cw"), "CW_LOCAL", "primetime_network"),
]

_TITLE_BAND_NEEDLES: list[tuple[tuple[str, ...], str]] = [
    # Real game cards only — studio "NFL Live" / countdown is sports_studio.
    (
        (
            "thursday night football",
            "monday night football",
            "sunday night football",
            "nfl football",
            "nfl game",
            "nfl on ",
            "nfl thanksgiving",
            "thanksgiving nfl",
        ),
        "live_nfl",
    ),
    (
        (
            "nfl live",
            "monday night countdown",
            "football night in america",
            "pardon the interruption",
            "around the horn",
            "sportscenter",
            "get up",
            "first take",
        ),
        "sports_studio",
    ),
    (("nba", "nhl", "mlb", "baseball", "basketball", "hockey"), "live_nba_nhl_mlb"),
    (("grammy", "oscar", "emmy", "cma award", "awards"), "live_awards"),
    (("dancing with the stars", "the voice", "american idol", "got talent", "masked singer"), "live_competition"),
    (("bachelor", "bachelorette", "survivor", "amazing race", "big brother"), "appointment_reality"),
    (("60 minutes", "dateline", "20/20", "nightline"), "primetime_network"),
    (("world news", "evening news", "nightly news", "abc news live", "cnn", "fox news"), "news_cable"),
]


def _is_nfl_game_title(title: str) -> bool:
    blob = f" {title or ''} ".lower()
    return any(
        n in blob
        for n in ("nfl on ", "nfl football", "nfl game", "nfl thanksgiving", "thanksgiving nfl")
    )


def _title_key(row: dict[str, Any]) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(row.get("title") or "").lower())


_CATALOG_SOURCES = frozenset({"major_programs", "live_windows"})


def _is_listing(row: dict[str, Any]) -> bool:
    """TV listing or web briefing. Weekday catalog rows are not listings."""
    return (
        not row.get("fill")
        and str(row.get("source") or "") not in _CATALOG_SOURCES
    )


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_et() -> datetime:
    return _now_utc().astimezone(ET)


def _parse_utc(value: Any) -> datetime | None:
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _map_network(network: str | None, title: str = "") -> tuple[str | None, str | None]:
    blob = f"{network or ''} {title}".lower()
    for needles, cid, band in _NETWORK_TO_CHANNEL:
        if any(n in blob for n in needles):
            return cid, band
    return None, None


def _band_from_title(title: str, genres: list[str] | None = None) -> str | None:
    blob = f"{title} {' '.join(genres or [])}".lower()
    for needles, band in _TITLE_BAND_NEEDLES:
        if any(n in blob for n in needles):
            return band
    gset = {str(g).lower() for g in (genres or [])}
    if "sports" in gset:
        return "live_nba_nhl_mlb"
    if "news" in gset:
        return "news_cable"
    return None


def _session_id(channel_id: str, start: datetime, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "session"
    return f"{channel_id}:{start.astimezone(ET).strftime('%Y%m%dT%H%M')}:{slug}"


def discover_sessions(
    *,
    root: Path | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    include_listings: bool = True,
    force_listings: bool = False,
) -> dict[str, Any]:
    """Gather timed sessions from internet + local catalogs."""
    from .coverage_farm import live_windows_et
    from .major_programs import upcoming_program_windows

    root = ensure_data_layout(root)
    local = _now_et()
    horizon_end = local + timedelta(hours=int(horizon_hours))
    sessions: list[dict[str, Any]] = []
    sources: dict[str, Any] = {
        "tvmaze": None,
        "major_programs": 0,
        "live_windows": 0,
        "llm_research": 0,
    }

    # 0) LLM+web research sessions (builder artifact; fail-open if missing)
    try:
        from .schedule_research import load_research_sessions

        llm_rows = load_research_sessions(root)
        for row in llm_rows:
            sessions.append(dict(row))
        sources["llm_research"] = len(llm_rows)
    except Exception as exc:  # noqa: BLE001
        sources["llm_research"] = {"ok": False, "error": str(exc)}

    # 1) Internet — TVMaze US schedule
    if include_listings:
        try:
            from .listings_enrich import fetch_listings

            days = max(2, int((horizon_hours + 23) // 24))
            cache = fetch_listings(root, days=days, force=bool(force_listings))
            sources["tvmaze"] = {
                "ok": True,
                "events": len(cache.get("events") or []),
                "errors": cache.get("errors") or [],
                "fetched_utc": cache.get("fetched_utc"),
            }
            for ev in cache.get("events") or []:
                start = _parse_utc(ev.get("start_utc"))
                if not start:
                    continue
                start_et = start.astimezone(ET)
                if start_et > horizon_end or start_et + timedelta(hours=3) < local:
                    continue
                runtime = int(ev.get("runtime_min") or 60)
                end = start + timedelta(minutes=max(15, runtime))
                title = str(ev.get("title") or "").strip()
                network = str(ev.get("network") or "")
                cid, net_band = _map_network(network, title)
                if not cid:
                    # Keep the published network. A route can be added later;
                    # until then the row can rank and cannot take a seat.
                    net_name = str(network or "").strip()
                    if not net_name:
                        continue
                    cid = net_name.upper()
                    net_band = "unspecified"
                band = _band_from_title(title, list(ev.get("genres") or [])) or net_band or "primetime_network"
                # Daytime soap/talk on network → daytime_tv. A live NFL card
                # keeps its band when the kick is before 5pm.
                hour = start_et.hour
                if band == "primetime_network" and 5 <= hour < 17 and not _is_nfl_game_title(title):
                    band = "daytime_tv"
                elif _is_nfl_game_title(title):
                    band = "live_nfl"
                sessions.append(
                    {
                        "session_id": _session_id(cid, start, title),
                        "title": title,
                        "channel_id": cid,
                        "network": network,
                        "start_et": start_et.isoformat(),
                        "end_et": end.astimezone(ET).isoformat(),
                        "start_utc": start.isoformat(),
                        "end_utc": end.isoformat(),
                        "roi_band": band,
                        "source": "tvmaze",
                        "search_query": title,
                        "genres": list(ev.get("genres") or []),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            sources["tvmaze"] = {"ok": False, "error": str(exc)}

    # 2) Local major-program catalog (appointment TV / NFL windows)
    try:
        for row in upcoming_program_windows(local, hours=horizon_hours):
            cid = str(
                row.get("home_channel_id")
                or row.get("channel_id")
                or row.get("id")
                or ""
            )
            # Prefer home channel when catalog uses program id as channel
            from .major_programs import MAJOR_PROGRAMS

            meta = MAJOR_PROGRAMS.get(str(row.get("id") or ""), {})
            if meta.get("home_channel_id"):
                cid = str(meta["home_channel_id"])
            elif meta.get("nav_route"):
                cid = str(meta["nav_route"])
            if not cid:
                continue
            start = _parse_utc(row.get("start_et") or row.get("start"))
            if start is None:
                try:
                    start = datetime.fromisoformat(str(row.get("start_et"))).replace(tzinfo=ET)
                except Exception:
                    continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=ET)
            start_et = start.astimezone(ET)
            end_raw = row.get("end_et") or row.get("end")
            try:
                end = datetime.fromisoformat(str(end_raw))
                if end.tzinfo is None:
                    end = end.replace(tzinfo=ET)
            except Exception:
                end = start_et + timedelta(hours=2)
            end_et = end.astimezone(ET)
            if end_et < local or start_et > horizon_end:
                continue
            band = str(row.get("roi") or meta.get("roi") or "appointment_reality")
            title = str(row.get("label") or row.get("id") or cid)
            sessions.append(
                {
                    "session_id": _session_id(cid, start_et, title),
                    "title": title,
                    "channel_id": cid,
                    "network": row.get("airs_on") or meta.get("airs_on"),
                    "start_et": start_et.isoformat(),
                    "end_et": end_et.isoformat(),
                    "start_utc": start_et.astimezone(timezone.utc).isoformat(),
                    "end_utc": end_et.astimezone(timezone.utc).isoformat(),
                    "roi_band": band if band else "appointment_reality",
                    "source": "major_programs",
                    "search_query": meta.get("search_query") or title,
                    "nav_route": meta.get("nav_route"),
                    "genres": list(meta.get("genres") or row.get("genres") or []),
                }
            )
            sources["major_programs"] = int(sources["major_programs"]) + 1
    except Exception as exc:  # noqa: BLE001
        sources["major_programs_error"] = str(exc)

    # 3) Sports live windows → synthetic sessions on ESPN / FOX when active soon
    try:
        for w in live_windows_et(local):
            start_s = str(w.get("start_local") or "20:00")
            end_s = str(w.get("end_local") or "23:00")
            sh, sm = (int(x) for x in start_s.split(":")[:2])
            eh, em = (int(x) for x in end_s.split(":")[:2])
            start_et = local.replace(hour=sh, minute=sm, second=0, microsecond=0)
            end_et = local.replace(hour=eh, minute=em, second=0, microsecond=0)
            if end_et <= start_et:
                end_et += timedelta(days=1)
            if end_et < local or start_et > horizon_end:
                continue
            kind = str(w.get("kind") or w.get("priority") or "sports")
            band = "live_nfl" if "nfl" in str(w.get("id") or "").lower() or "football" in str(w.get("label") or "").lower() else "live_nba_nhl_mlb"
            if "award" in str(w.get("id") or "").lower():
                band = "live_awards"
            cid = "ESPN_US" if band != "live_awards" else "ABC_LOCAL_FLAGSHIP"
            title = str(w.get("label") or w.get("id") or "live window")
            sessions.append(
                {
                    "session_id": _session_id(cid, start_et, title),
                    "title": title,
                    "channel_id": cid,
                    "network": "ESPN" if cid.startswith("ESPN") else "ABC",
                    "start_et": start_et.isoformat(),
                    "end_et": end_et.isoformat(),
                    "start_utc": start_et.astimezone(timezone.utc).isoformat(),
                    "end_utc": end_et.astimezone(timezone.utc).isoformat(),
                    "roi_band": band,
                    "source": "live_windows",
                    "search_query": title,
                    "genres": [kind],
                    "note": w.get("note"),
                }
            )
            sources["live_windows"] = int(sources["live_windows"]) + 1
    except Exception as exc:  # noqa: BLE001
        sources["live_windows_error"] = str(exc)

    # Dedupe by session_id (prefer tvmaze > major_programs > live_windows)
    priority = {"llm_research": -1, "tvmaze": 0, "major_programs": 1, "live_windows": 2}
    best: dict[str, dict[str, Any]] = {}
    for s in sessions:
        sid = str(s.get("session_id") or "")
        if not sid:
            continue
        prev = best.get(sid)
        if not prev or priority.get(str(s.get("source")), 9) < priority.get(str(prev.get("source")), 9):
            best[sid] = s
    # Same title on the same channel inside 30m is one airing. A different
    # title (game vs catalog show) stays so the larger audience can win the seat.
    collapsed: list[dict[str, Any]] = []
    for s in sorted(best.values(), key=lambda r: str(r.get("start_et") or "")):
        st = _parse_utc(s.get("start_utc")) or _parse_utc(s.get("start_et"))
        key = _title_key(s)
        dup = False
        for other in collapsed:
            if str(other.get("channel_id")) != str(s.get("channel_id")):
                continue
            if _title_key(other) != key:
                continue
            ot = _parse_utc(other.get("start_utc")) or _parse_utc(other.get("start_et"))
            if st and ot and abs((st - ot).total_seconds()) < 1800:
                dup = True
                break
        if not dup:
            collapsed.append(s)

    collapsed = soft_extend_live_sports_ends(collapsed)
    collapsed = [stamp_openability(s) for s in collapsed]

    return {
        "ok": True,
        "horizon_hours": horizon_hours,
        "local_et": local.isoformat(),
        "horizon_end_et": horizon_end.isoformat(),
        "sources": sources,
        "sessions": collapsed,
        "n": len(collapsed),
    }


_LIVE_SPORTS_BANDS = frozenset(
    {
        "live_nfl",
        "live_nba_nhl_mlb",
        "live_awards",
        "holiday NFL window",
    }
)
_MAX_SPORTS_OVERRUN = timedelta(hours=2)


def _is_live_sports_session(row: dict[str, Any]) -> bool:
    band = str(row.get("roi_band") or "")
    if band in _LIVE_SPORTS_BANDS or "nfl" in band.lower():
        return True
    title = str(row.get("title") or "")
    if _is_nfl_game_title(title):
        return True
    blob = title.lower()
    return "nfl" in blob and any(
        n in blob for n in ("game", "football", "thanksgiving", "on cbs", "on nbc", "on fox")
    )


def soft_extend_live_sports_ends(
    sessions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep a live sports airing seated past its cited end time.

    Soft end = earlier of (next different show on that channel, hard end + 2h).
    Fill must not steal that overrun seat — the extended row stays in the ladder.
    """
    indexed = [dict(s) for s in sessions]
    by_ch: dict[str, list[tuple[datetime, int]]] = {}
    for i, s in enumerate(indexed):
        cid = str(s.get("channel_id") or "").upper()
        st = _parse_utc(s.get("start_utc")) or _parse_utc(s.get("start_et"))
        if cid and st:
            by_ch.setdefault(cid, []).append((st, i))
    for cid in by_ch:
        by_ch[cid].sort(key=lambda t: t[0])

    for i, s in enumerate(indexed):
        if not _is_live_sports_session(s):
            continue
        hard_end = _parse_utc(s.get("end_utc")) or _parse_utc(s.get("end_et"))
        if not hard_end:
            continue
        soft = hard_end + _MAX_SPORTS_OVERRUN
        cid = str(s.get("channel_id") or "").upper()
        my_key = _title_key(s)
        for st, j in by_ch.get(cid, []):
            if j == i or st <= hard_end:
                continue
            if _title_key(indexed[j]) == my_key:
                continue
            soft = min(soft, st)
            break
        if soft > hard_end:
            s["end_et"] = soft.astimezone(ET).isoformat()
            s["end_utc"] = soft.astimezone(timezone.utc).isoformat()
            s["soft_end"] = True
            s["hard_end_et"] = hard_end.astimezone(ET).isoformat()
    return indexed


# Channels we can open on Streamers (nav or US-local section).
# Listing names the ranker may see once channel_id is no longer an allowlist.
# Playback still needs a Streamers route; the audience number stays the rank.
_NETWORK_ALIAS: dict[str, str] = {
    "CBS": "CBS_LOCAL_FLAGSHIP",
    "NBC": "NBC_LOCAL_FLAGSHIP",
    "ABC": "ABC_LOCAL_FLAGSHIP",
    "FOX": "FOX_LOCAL_FLAGSHIP",
    "ESPN": "ESPN_US",
    "ESPN2": "ESPN2_US",
    "CNN": "CNN_US",
    "FOX NEWS": "FOX_NEWS_US",
    "FOX NEWS CHANNEL": "FOX_NEWS_US",
    "FOXNEWS": "FOX_NEWS_US",
    "ESPN 2": "ESPN2_US",
    "MSNBC": "MSNBC_US",
    "TNT": "TNT_US",
    "PRIME": "PRIME_VIDEO",
    "PRIME VIDEO": "PRIME_VIDEO",
    "AMAZON": "PRIME_VIDEO",
    "AMAZON PRIME": "PRIME_VIDEO",
}


_OPENABLE_NAV: dict[str, dict[str, Any]] = {
    "FOX_NEWS_US": {"nav_route": "FOX_NEWS_US", "open_via": "nav"},
    "CNN_US": {"nav_route": "CNN_US", "open_via": "nav"},
    "ESPN_US": {"nav_route": "ESPN_US", "open_via": "nav"},
    "ESPN2_US": {"nav_route": "ESPN2_US", "open_via": "nav"},
    "TNT_US": {"nav_route": "TNT_US", "open_via": "nav"},
    "CBS_LOCAL_FLAGSHIP": {"open_via": "local", "local_network": "CBS"},
    "NBC_LOCAL_FLAGSHIP": {"open_via": "local", "local_network": "NBC"},
    "ABC_LOCAL_FLAGSHIP": {"open_via": "local", "local_network": "ABC"},
    "FOX_LOCAL_FLAGSHIP": {"open_via": "local", "local_network": "FOX"},
    "PRIME_VIDEO": {"open_via": "schedule_walk"},
}

# Guide parents for a sport. Never AMAZON SPORTS. The first name is the
# section to open; the rest are the other packs of that same sport.
_LEAGUE_PARENTS: dict[str, tuple[str, ...]] = {
    "NFL": ("NFL T", "NFL A", "NFL Y"),
    "NBA": ("NBA SECTION", "NBA SECTION 2", "NBA SECTION 3"),
    "WNBA": ("NBA SECTION", "NBA-WNBA TEAMS/CHANNELS"),
    "NHL": ("NHL SECTION", "NHL SECTION 2", "NHL SECTION 3"),
    "MLB": ("MLB SECTION", "MLB SECTION 2", "MLB SECTION 3"),
    "CFB": ("NCAA FOOTBALL 1", "NCAA FOOTBALL 2"),
    "CBB": ("NCAA BASKETBALL 1", "NCAA BASKETBALL 2"),
    "MLS": ("MLS", "MLS 2"),
    "EPL": ("EPL",),
    "GOLF": ("GOLF SECTION",),
}

_SOURCE_LEAGUE = {
    "NFL": "NFL",
    "NBA": "NBA",
    "WNBA": "WNBA",
    "NHL": "NHL",
    "MLB": "MLB",
    "CFB": "CFB",
    "NCAAF": "CFB",
    "CBB": "CBB",
    "NCAAB": "CBB",
    "MLS": "MLS",
    "EPL": "EPL",
    "GOLF": "GOLF",
}

# Last word of a "Team at Team" title. A name in two leagues stays a set
# so the other team can break the tie (Rangers is NHL and MLB).
_NICK_LEAGUES: dict[str, frozenset[str]] = {}
for _league, _names in {
    "NFL": (
        "CARDINALS", "FALCONS", "RAVENS", "BILLS", "PANTHERS", "BEARS",
        "BENGALS", "BROWNS", "COWBOYS", "BRONCOS", "LIONS", "PACKERS",
        "TEXANS", "COLTS", "JAGUARS", "CHIEFS", "RAIDERS", "CHARGERS",
        "RAMS", "DOLPHINS", "VIKINGS", "PATRIOTS", "SAINTS", "GIANTS",
        "JETS", "EAGLES", "STEELERS", "49ERS", "SEAHAWKS", "BUCCANEERS",
        "TITANS", "COMMANDERS",
    ),
    "NBA": (
        "HAWKS", "CELTICS", "NETS", "HORNETS", "BULLS", "CAVALIERS",
        "MAVERICKS", "NUGGETS", "PISTONS", "WARRIORS", "ROCKETS", "PACERS",
        "CLIPPERS", "LAKERS", "GRIZZLIES", "HEAT", "BUCKS", "TIMBERWOLVES",
        "PELICANS", "KNICKS", "THUNDER", "MAGIC", "76ERS", "SUNS",
        "BLAZERS", "KINGS", "SPURS", "RAPTORS", "JAZZ", "WIZARDS",
    ),
    "NHL": (
        "BRUINS", "SABRES", "FLAMES", "HURRICANES", "BLACKHAWKS", "AVALANCHE",
        "BLUE JACKETS", "STARS", "RED WINGS", "OILERS", "PANTHERS", "WILD",
        "CANADIENS", "PREDATORS", "DEVILS", "ISLANDERS", "RANGERS", "SENATORS",
        "FLYERS", "PENGUINS", "SHARKS", "KRAKEN", "BLUES", "LIGHTNING",
        "MAPLE LEAFS", "LEAFS", "CANUCKS", "GOLDEN KNIGHTS", "CAPITALS",
        "JETS",
    ),
    "MLB": (
        "ORIOLES", "RED SOX", "WHITE SOX", "GUARDIANS", "TIGERS", "ASTROS",
        "ROYALS", "ANGELS", "DODGERS", "BREWERS", "TWINS", "METS", "YANKEES",
        "ATHLETICS", "PHILLIES", "PIRATES", "PADRES", "GIANTS", "MARINERS",
        "CARDINALS", "RAYS", "RANGERS", "BLUE JAYS", "NATIONALS",
    ),
}.items():
    for _name in _names:
        _NICK_LEAGUES[_name] = frozenset(set(_NICK_LEAGUES.get(_name, frozenset())) | {_league})


def sport_guide_parents(title: str, sources: Any = None) -> tuple[str, ...]:
    """Parent sections for this game. Empty when it is not a known sport.

    League on the schedule wins. Otherwise the two team names have to agree.
    Amazon Sports is not a parent.
    """
    tokens = {str(s).strip().upper() for s in (sources or []) if str(s).strip()}
    for token in tokens:
        league = _SOURCE_LEAGUE.get(token)
        if league and league in _LEAGUE_PARENTS:
            return _LEAGUE_PARENTS[league]
    league = _league_from_title(title)
    if league and league in _LEAGUE_PARENTS:
        return _LEAGUE_PARENTS[league]
    # A school matchup is not a network route. Look in the college sections.
    upper = re.sub(r"\s+", " ", (title or "").upper())
    if re.search(r"\b(?:AT|VS\.?)\b", upper):
        if "FOOTBALL" in upper:
            return _LEAGUE_PARENTS["CFB"]
        if "BASKETBALL" in upper:
            return _LEAGUE_PARENTS["CBB"]
        return _LEAGUE_PARENTS["CBB"] + _LEAGUE_PARENTS["CFB"]
    return ()


def _league_from_title(title: str) -> str | None:
    upper = re.sub(r"\s+", " ", (title or "").upper()).strip()
    if "NIGHTCAP" in upper or re.search(r"\bNFL\b", upper):
        return "NFL"
    if "COLLEGE FOOTBALL" in upper:
        return "CFB"
    if "COLLEGE BASKETBALL" in upper:
        return "CBB"
    parts = re.split(r"\s+(?:AT|VS\.?)\s+", upper)
    if len(parts) < 2:
        return None
    found: list[frozenset[str]] = []
    for part in parts[:2]:
        words = re.findall(r"[A-Z0-9]+", part)
        keys = []
        if words:
            keys.append(words[-1])
        if len(words) >= 2:
            keys.append(f"{words[-2]} {words[-1]}")
        leagues: set[str] = set()
        for key in keys:
            leagues |= set(_NICK_LEAGUES.get(key, frozenset()))
        if leagues:
            found.append(frozenset(leagues))
    if not found:
        return None
    common = set.intersection(*(set(item) for item in found)) if len(found) > 1 else set(found[0])
    if len(common) == 1:
        return next(iter(common))
    return None

# Always-on fill when a half-hour has too few real sessions.
_FILL_CHANNELS: tuple[tuple[str, str, str, float], ...] = (
    ("FOX_NEWS_US", "FOX News (always-on fill)", "news_cable", 1.5),
    ("CNN_US", "CNN (always-on fill)", "news_cable", 1.2),
    ("CBS_LOCAL_FLAGSHIP", "CBS local (always-on fill)", "local_news", 1.0),
    ("NBC_LOCAL_FLAGSHIP", "NBC local (always-on fill)", "local_news", 1.0),
    ("ABC_LOCAL_FLAGSHIP", "ABC local (always-on fill)", "local_news", 1.0),
    ("ESPN_US", "ESPN (always-on fill)", "sports_studio", 0.5),
)

MIN_SLOT_TOP = 4  # fill until at least this many openable rows


def stamp_openability(session: dict[str, Any]) -> dict[str, Any]:
    """Every named channel is assigned. A known route is used when we have one.

    A channel that is not on the saved map is still played: the guide walk
    opens a section with that name and the show title as the row. Only a
    blank channel id is refused.
    """
    row = dict(session)
    raw = str(row.get("channel_id") or "").strip()
    if not raw:
        row["openable"] = False
        row["open_block_reason"] = "no_channel"
        return row
    cid = raw.upper()
    if cid in _NETWORK_ALIAS:
        row["listed_channel"] = cid
        cid = _NETWORK_ALIAS[cid]
        row["channel_id"] = cid
    meta = _OPENABLE_NAV.get(cid)
    row["openable"] = True
    row.pop("open_block_reason", None)
    if meta:
        row.setdefault("nav_route", meta.get("nav_route") or cid)
        row.setdefault("open_via", meta.get("open_via") or "nav")
        if meta.get("local_network"):
            row["local_network"] = meta["local_network"]
        if meta.get("parent"):
            row["schedule_parent"] = meta["parent"]
    elif not (
        row.get("nav_route")
        or str(row.get("open_via") or "") in {"nav", "local", "search", "schedule_walk"}
    ):
        row["open_via"] = "schedule_walk"
        row["schedule_parent"] = str(row.get("channel_id") or cid)
    # The schedule call names the parents to try. The sport list is only
    # the fallback when that call did not name any.
    localish = "LOCAL" in cid or cid.endswith("_FLAGSHIP")
    guide_row = str(row.get("guide_row") or row.get("schedule_guide_row") or "").strip()
    if guide_row:
        row["schedule_guide_row"] = guide_row
    named: list[str] = []
    for raw_parent in row.get("parents") or []:
        name = str(raw_parent or "").strip()
        if name and name not in named:
            named.append(name)
        if len(named) == 5:
            break
    if named and not localish:
        row["schedule_parents"] = named
        row["schedule_parent"] = named[0]
        row["open_via"] = "schedule_walk"
        return row
    parents = () if localish else sport_guide_parents(
        str(row.get("title") or ""), row.get("sources")
    )
    if parents:
        row["schedule_parents"] = list(parents)
        row["schedule_parent"] = parents[0]
        row["open_via"] = "schedule_walk"
    elif str(row.get("schedule_parent") or "").upper() == "AMAZON SPORTS":
        row.pop("schedule_parent", None)
    return row


def _fill_sessions_for_slot(
    slot_start: datetime,
    slot_end: datetime,
    *,
    already: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Synthetic always-on sessions so thin slots still have a top-10."""
    used = {str(s.get("channel_id") or "").upper() for s in already}
    out: list[dict[str, Any]] = []
    for cid, title, band, viewers_m in _FILL_CHANNELS:
        if cid in used:
            continue
        row = stamp_openability(
            {
                "session_id": _session_id(cid, slot_start, title),
                "title": title,
                "channel_id": cid,
                "start_et": slot_start.isoformat(),
                "end_et": slot_end.isoformat(),
                "start_utc": slot_start.astimezone(timezone.utc).isoformat(),
                "end_utc": slot_end.astimezone(timezone.utc).isoformat(),
                "roi_band": band,
                "source": "always_on_fill",
                "fill": True,
                "expected_viewers_m": viewers_m,
            }
        )
        out.append(row)
        used.add(cid)
    return out


def _program_fingerprint(title: Any) -> str:
    """Collapse guide noise so the same live game on two networks is one program."""
    text = str(title or "").casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    drop = {
        "live",
        "hd",
        "uhd",
        "new",
        "replay",
        "encore",
        "football",
        "nfl",
        "game",
        "vs",
        "at",
        "the",
    }
    parts = [p for p in text.split() if p and p not in drop]
    return " ".join(parts[:8])


def dual_pack(top: list[dict[str, Any]], *, k: int = 2) -> list[dict[str, Any]]:
    """Best K distinct openable channels — never the same program twice."""
    picks: list[dict[str, Any]] = []
    seen_ch: set[str] = set()
    seen_prog: set[str] = set()
    for row in top:
        if not row.get("openable", True):
            continue
        cid = str(row.get("channel_id") or "").upper()
        if not cid or cid in seen_ch:
            continue
        prog = _program_fingerprint(row.get("title"))
        if prog and prog in seen_prog:
            continue
        seen_ch.add(cid)
        if prog:
            seen_prog.add(prog)
        picks.append(row)
        if len(picks) >= k:
            break
    return picks


def _slot_start_key(start_et: Any) -> str | None:
    dt = _parse_utc(start_et)
    if dt is None:
        return None
    et = dt.astimezone(ET)
    et = et.replace(minute=(0 if et.minute < 30 else 30), second=0, microsecond=0)
    return et.isoformat()


def overlay_gpt_slots(
    base_slots: list[dict[str, Any]],
    gpt_slots: list[dict[str, Any]],
    *,
    max_streams: int = 2,
    top_n: int = DEFAULT_TOP_N,
) -> tuple[list[dict[str, Any]], int]:
    """Rerank with GPT; keep listing ladder under it; dual_pack always openable.

    GPT does not replace the full top-N ladder. Openable GPT rows lead; missing
    seats are filled from the base ladder so dual_pack can still pick 2 channels.
    """
    k = max(1, int(max_streams))
    want_top = max(1, int(top_n))
    by_start: dict[str, dict[str, Any]] = {}
    for sl in gpt_slots or []:
        key = _slot_start_key(sl.get("start_et"))
        if key:
            by_start[key] = sl
    if not by_start:
        return list(base_slots or []), 0
    out: list[dict[str, Any]] = []
    n = 0
    for sl in base_slots or []:
        row = dict(sl)
        key = _slot_start_key(row.get("start_et"))
        gpt = by_start.get(key or "")
        if gpt and (gpt.get("dual_pack") or gpt.get("top")):
            gpt_rows = [
                stamp_openability(dict(r))
                for r in (gpt.get("top") or [])
                if isinstance(r, dict)
            ]
            gpt_rows.sort(
                key=lambda r: (
                    -float(r.get("expected_viewers_m") or 0),
                    int(r.get("rank") or 99),
                )
            )
            base_rows = [
                stamp_openability(dict(r))
                for r in (row.get("top") or [])
                if isinstance(r, dict)
            ]
            merged: list[dict[str, Any]] = []
            seen: set[str] = set()
            for r in gpt_rows:
                cid = str(r.get("channel_id") or "").upper()
                if not cid or cid in seen or not r.get("openable"):
                    continue
                merged.append({**r, "from_gpt": True})
                seen.add(cid)
            for r in base_rows:
                cid = str(r.get("channel_id") or "").upper()
                if not cid or cid in seen or not r.get("openable"):
                    continue
                merged.append({**r, "from_ladder": True})
                seen.add(cid)
            # Honesty: closed GPT rows after openables (not for dual_pack).
            for r in gpt_rows:
                cid = str(r.get("channel_id") or "").upper()
                if not cid or cid in seen:
                    continue
                merged.append({**r, "from_gpt": True})
                seen.add(cid)
            for i, item in enumerate(merged):
                item["rank"] = i + 1
            row["top"] = merged[:want_top] if merged else list(row.get("top") or [])
            row["dual_pack"] = dual_pack(merged, k=k)
            row["from_gpt"] = True
            row["gpt_overlay"] = True
            row["ladder_kept"] = True
            n += 1
        out.append(row)
    return out, n


# Morning/daytime DMA news fills — interchangeable for settle. Appointment
# locals (Masked Singer, CMA, Survivor) keep their exact channel_id.
FUNGIBLE_LOCAL_BANDS = frozenset({"local_news", "daytime_tv", "news_cable"})


def is_local_flagship(channel_id: str | None) -> bool:
    cid = str(channel_id or "").upper()
    return bool(cid) and cid.endswith("_LOCAL_FLAGSHIP")


def is_fungible_local(
    channel_id: str | None, *, roi_band: str | None = None
) -> bool:
    """True for CBS/NBC/ABC/FOX local news fills — not live appointment locals."""
    if not is_local_flagship(channel_id):
        return False
    band = str(roi_band or "").strip()
    if band and band not in FUNGIBLE_LOCAL_BANDS:
        return False
    return True


def stabilize_local_seat_channels(
    chunks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Passthrough — GPT dual_pack is the seat want.

    Formerly rewrote fungible locals across adjacent 30m chunks
    (``local_settle_hold``: e.g. ABC→NBC) when Checkpoint A flipped near-ties.
    That layer lied about the GPT schedule and blocked the thin path
    (research → board → desk). Seat open must follow the published pack;
    do not invent a different channel here.
    """
    return list(chunks or [])


def _floor_slot(dt: datetime, *, slot_minutes: int) -> datetime:
    local = dt.astimezone(ET)
    minute = (local.minute // int(slot_minutes)) * int(slot_minutes)
    return local.replace(minute=minute, second=0, microsecond=0)


def _overlaps_slot(
    session: dict[str, Any],
    slot_start: datetime,
    slot_end: datetime,
) -> bool:
    start = _parse_utc(session.get("start_utc")) or _parse_utc(session.get("start_et"))
    end = _parse_utc(session.get("end_utc")) or _parse_utc(session.get("end_et"))
    if not start or not end:
        return False
    start_et, end_et = start.astimezone(ET), end.astimezone(ET)
    return start_et < slot_end and end_et > slot_start


def score_sessions(
    sessions: list[dict[str, Any]],
    *,
    root: Path | None = None,
    now: datetime | None = None,
    slot_start: datetime | None = None,
    slot_end: datetime | None = None,
) -> list[dict[str, Any]]:
    """Attach viewers × scarcity value; sort best-first.

    When ``slot_start``/``slot_end`` given, rank only for that block (no global
    "soon" bias) — best content *in that half-hour*.
    """
    from .coverage_farm import (
        ROI_BAND_LABELS,
        ROI_LADDER,
        _channel_minutes,
        data_scarcity_for,
    )

    root = ensure_data_layout(root)
    local = (now or _now_et()).astimezone(ET)
    channel_mins = _channel_minutes(root)
    from .viewer_trends import match_expected_viewers

    scored: list[dict[str, Any]] = []
    for s in sessions:
        if slot_start is not None and slot_end is not None:
            if not _overlaps_slot(s, slot_start, slot_end):
                continue
        band = str(s.get("roi_band") or "unspecified")
        cid = str(s.get("channel_id") or "")
        start = _parse_utc(s.get("start_utc")) or _parse_utc(s.get("start_et"))
        end = _parse_utc(s.get("end_utc")) or _parse_utc(s.get("end_et"))
        hour = start.astimezone(ET).hour if start else local.hour
        trend = match_expected_viewers(
            title=str(s.get("title") or ""),
            channel_id=cid,
            start_et_hour=hour,
            root=root,
        )
        try:
            stated_m = float(s.get("expected_viewers_m") or 0.0)
        except (TypeError, ValueError):
            stated_m = 0.0
        trend_m = float(trend.get("expected_viewers_m") or 0.0)
        basis = str(s.get("audience_basis") or "")
        if basis == "cited":
            expected_m = stated_m
        elif basis == "estimated":
            expected_m = trend_m
        else:
            expected_m = max(stated_m, trend_m)
        if trend.get("band_hint") == "live_nfl" or _is_nfl_game_title(str(s.get("title") or "")):
            if band in {"daytime_tv", "primetime_network", "sports_studio", "news_cable"}:
                band = "live_nfl"
        viewers_rank = ROI_LADDER.index(band) if band in ROI_LADDER else len(ROI_LADDER)
        mins = float(channel_mins.get(cid.upper(), 0.0))
        scarcity = data_scarcity_for(cid, roi_band=band, channel_minutes=mins)
        need = float(scarcity.get("need_minutes") or 0)
        # Research-first: expected audience millions, then scarcity, then band.
        if slot_start is None:
            urgency = 3
            if start and end:
                start_et = start.astimezone(ET)
                end_et = end.astimezone(ET)
                if start_et <= local <= end_et:
                    urgency = 0
                elif local < start_et <= local + timedelta(hours=3):
                    urgency = 1
                elif local < start_et <= local + timedelta(hours=12):
                    urgency = 2
            # Audience is the rank. The band index never outruns it.
            score_tuple = (
                urgency,
                -expected_m,
                -need,
                str(s.get("start_et") or ""),
                cid,
            )
            urgency_label = {0: "live_now", 1: "soon_3h", 2: "today_12h", 3: "horizon"}.get(
                urgency, "horizon"
            )
        else:
            cover = 0
            if start and end:
                start_et, end_et = start.astimezone(ET), end.astimezone(ET)
                overlap = max(
                    0.0,
                    (min(end_et, slot_end) - max(start_et, slot_start)).total_seconds(),
                )
                cover = -overlap
            # Audience first. Scarcity only breaks a tie. Fill and weekday
            # catalog stay behind a real listing.
            score_tuple = (
                1 if s.get("fill") else 0,
                1 if str(s.get("source") or "") in _CATALOG_SOURCES else 0,
                -expected_m,
                -need,
                cover,
                str(s.get("start_et") or ""),
                cid,
            )
            urgency_label = "in_slot"
        row = dict(s)
        row["roi_band"] = band
        row["roi_label"] = ROI_BAND_LABELS.get(band, band)
        row["viewers_rank"] = viewers_rank
        row["expected_viewers_m"] = expected_m
        row["viewer_trend"] = trend
        row["urgency_label"] = urgency_label
        row["data_need"] = scarcity
        row["value_why"] = (
            f"~{expected_m:.1f}M viewers ({trend.get('match')}/{trend.get('source')}) · "
            f"data={scarcity.get('scarcity_label')} "
            f"({scarcity.get('have_minutes')}m / {scarcity.get('target_minutes')}m)"
        )
        row["_score"] = score_tuple
        scored.append(row)
    scored.sort(key=lambda r: r["_score"])
    # Distinct channels first in a slot ladder (don't fill top-10 with ESPN×10).
    seen_ch: set[str] = set()
    distinct: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    for row in scored:
        cid = str(row.get("channel_id") or "").upper()
        if cid and cid not in seen_ch:
            seen_ch.add(cid)
            distinct.append(row)
        else:
            rest.append(row)
    ordered = distinct + rest
    for i, row in enumerate(ordered):
        row["rank"] = i + 1
        row.pop("_score", None)
    return ordered


def _slot_row(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "rank": s.get("rank"),
        "title": s.get("title"),
        "channel_id": s.get("channel_id"),
        "start_et": s.get("start_et"),
        "end_et": s.get("end_et"),
        "roi_band": s.get("roi_band"),
        "expected_viewers_m": s.get("expected_viewers_m"),
        "audience_basis": s.get("audience_basis"),
        "openable": bool(s.get("openable", False)),
        "open_via": s.get("open_via"),
        "nav_route": s.get("nav_route"),
        "fill": bool(s.get("fill")),
        "why": s.get("value_why"),
        "source": s.get("source"),
    }


def chunks_from_checkpoint_a(
    slots: list[dict[str, Any]],
    *,
    max_streams: int = 2,
) -> list[dict[str, Any]]:
    """90/10 finish: A slot dual_packs become the 48h timeline chunks.

    Downstream board/desk already read ``regimented_chunks_48h`` / now_chunk.
    Feeding A's dual_pack here closes Checkpoint A without fine-tuning research.
    """
    k = max(1, int(max_streams))
    out: list[dict[str, Any]] = []
    for sl in slots or []:
        pack = list(sl.get("dual_pack") or [])
        if len(pack) < k:
            # Backfill from top openable when dual_pack is thin.
            seen = {
                str(p.get("channel_id") or "").upper()
                for p in pack
                if p.get("channel_id")
            }
            for row in sl.get("top") or []:
                if not row.get("openable", True):
                    continue
                cid = str(row.get("channel_id") or "").upper()
                if not cid or cid in seen:
                    continue
                pack.append(row)
                seen.add(cid)
                if len(pack) >= k:
                    break
        channels = [
            str(p.get("channel_id") or "").strip()
            for p in pack[:k]
            if str(p.get("channel_id") or "").strip()
        ]
        if not channels:
            continue
        out.append(
            {
                "start_et": sl.get("start_et"),
                "end_et": sl.get("end_et"),
                "chunk_minutes": int(sl.get("slot_minutes") or DEFAULT_SLOT_MINUTES),
                "block_id": "checkpoint_a",
                "why": (
                    f"Checkpoint A dual_pack · {sl.get('label') or ''} · "
                    f"audience top {k}"
                ).strip(),
                "channels": channels,
                "dual_pack": pack[:k],
                "from_checkpoint_a": True,
                "booked": False,
                "skip": False,
            }
        )
    # Do not run local_settle_hold — channels stay GPT dual_pack as written.
    return out


def build_slot_ladders(
    sessions: list[dict[str, Any]],
    *,
    root: Path | None = None,
    now: datetime | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    slot_minutes: int = DEFAULT_SLOT_MINUTES,
    top_n: int = DEFAULT_TOP_N,
    fill_thin: bool = True,
    max_streams: int = 2,
) -> list[dict[str, Any]]:
    """For each 30m block: top-N openable sessions + fill + dual pack."""
    local = (now or _now_et()).astimezone(ET)
    start = _floor_slot(local, slot_minutes=slot_minutes)
    end = local + timedelta(hours=int(horizon_hours))
    stamped = [stamp_openability(s) for s in sessions]
    slots: list[dict[str, Any]] = []
    cursor = start
    step = timedelta(minutes=int(slot_minutes))
    k = max(1, int(max_streams))
    while cursor < end:
        slot_end = cursor + step
        ranked = score_sessions(
            stamped,
            root=root,
            now=local,
            slot_start=cursor,
            slot_end=slot_end,
        )
        # Prefer openable; keep closed at the end for research honesty.
        openable = [s for s in ranked if s.get("openable")]
        closed = [s for s in ranked if not s.get("openable")]
        merged = openable + closed
        # Weekday catalog (TNF, Traitors, Big Brother) only when this half
        # hour has no listing and no web event.
        if any(_is_listing(s) and s.get("openable") for s in merged):
            merged = [
                s
                for s in merged
                if str(s.get("source") or "") not in _CATALOG_SOURCES
            ]
        openable_channels = {
            str(s.get("channel_id") or "").upper()
            for s in merged
            if _is_listing(s) and s.get("openable") and s.get("channel_id")
        }
        n_listings = len(openable_channels)
        filled_n = 0
        # Fill only pads empty seats. Soft-extended live sports stay in
        # ``merged`` above, and fill sorts last so it cannot outrank them.
        if fill_thin and n_listings < k:
            fills = _fill_sessions_for_slot(cursor, slot_end, already=merged)
            if fills:
                # Score fills with trends so order stays honest.
                scored_fills = score_sessions(
                    fills, root=root, now=local, slot_start=cursor, slot_end=slot_end
                )
                # Append fills not already present.
                have = {str(s.get("channel_id") or "").upper() for s in merged}
                for f in scored_fills:
                    cid = str(f.get("channel_id") or "").upper()
                    if cid in have:
                        continue
                    f["openable"] = True
                    f["fill"] = True
                    merged.append(f)
                    have.add(cid)
                    filled_n += 1
                # Re-rank openable+fill by expected viewers.
                openable2 = [s for s in merged if s.get("openable")]
                closed2 = [s for s in merged if not s.get("openable")]
                merged = openable2 + closed2

        def _audience_key(r: dict[str, Any]) -> tuple[Any, ...]:
            need = 0.0
            data_need = r.get("data_need")
            if isinstance(data_need, dict):
                need = float(data_need.get("need_minutes") or 0)
            return (
                1 if r.get("fill") else 0,
                -float(r.get("expected_viewers_m") or 0),
                -need,
            )

        # Nielsen order, including shows we cannot tune. The seat walk skips
        # those and takes the next highest audience we can open.
        merged.sort(key=_audience_key)

        top = merged[: max(1, int(top_n))]
        # Ensure every top row has openability stamped.
        top = [stamp_openability(s) for s in top]
        for i, s in enumerate(top):
            s["rank"] = i + 1
        # Seats walk the full audience list. The top 10 is the display.
        # An untunable show in that ten must not hide a channel we can open.
        pack = dual_pack(merged, k=k)
        slots.append(
            {
                "start_et": cursor.isoformat(),
                "end_et": slot_end.isoformat(),
                "label": cursor.strftime("%a %H:%M"),
                "slot_minutes": int(slot_minutes),
                "n_candidates": len(ranked),
                "n_openable": len([s for s in merged if s.get("openable")]),
                "filled_n": filled_n,
                "top": [_slot_row(s) for s in top],
                "dual_pack": [_slot_row(s) for s in pack],
            }
        )
        cursor = slot_end
    return slots


def rank_valuable_sessions(
    *,
    root: Path | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    top_n: int = DEFAULT_TOP_N,
    slot_minutes: int = DEFAULT_SLOT_MINUTES,
    include_listings: bool = True,
    force_listings: bool = False,
    research: bool = True,
    research_force: bool = False,
    research_fixture: Any = None,
    as_of: Any = None,
    research_horizon_hours: int | None = None,
    research_top_per_slot: int | None = None,
    max_streams: int = 2,
) -> dict[str, Any]:
    """Checkpoint A: research viewers → discover airings → per-slot top-N.

    Done when ``chunks`` (dual_pack timeline) is present for capacity/select.
    """
    root = ensure_data_layout(root)
    research_note: dict[str, Any] = {"attempted": False}
    llm_note: dict[str, Any] = {"attempted": False}
    if research:
        # Prefer LLM+web briefing (Call 1); keep ESPN scrape as soft garnish.
        try:
            from .schedule_research import (
                DEFAULT_RESEARCH_HORIZON_H,
                DEFAULT_TOP_PER_SLOT,
                run_schedule_research,
            )

            llm_note = run_schedule_research(
                root=root,
                horizon_hours=int(
                    research_horizon_hours
                    if research_horizon_hours is not None
                    else DEFAULT_RESEARCH_HORIZON_H
                ),
                top_per_slot=int(
                    research_top_per_slot
                    if research_top_per_slot is not None
                    else DEFAULT_TOP_PER_SLOT
                ),
                force=bool(research_force),
                fixture=research_fixture,
                allow_fixture_fallback=False,
                as_of=as_of,
                include_listings_grid=False,
            )
        except Exception as exc:  # noqa: BLE001
            llm_note = {"attempted": True, "ok": False, "error": str(exc)}
        try:
            from .viewer_trends import research_enrich

            scrape = research_enrich(root=root)
            research_note = {
                "attempted": True,
                "ok": bool(llm_note.get("ok") or scrape.get("ok")),
                "llm": {
                    k: llm_note.get(k)
                    for k in (
                        "ok",
                        "cached",
                        "via",
                        "source",
                        "n_events",
                        "confidence_avg",
                        "researched_utc",
                        "error",
                    )
                    if llm_note.get(k) is not None
                },
                "web_scrape": {
                    k: scrape.get(k)
                    for k in ("ok", "source", "notes", "path")
                    if scrape.get(k) is not None
                },
            }
        except Exception as exc:  # noqa: BLE001
            research_note = {
                "attempted": True,
                "ok": bool(llm_note.get("ok")),
                "llm": llm_note,
                "web_scrape": {"ok": False, "error": str(exc)},
            }
    discovered = discover_sessions(
        root=root,
        horizon_hours=horizon_hours,
        include_listings=include_listings,
        force_listings=force_listings,
    )
    sessions = list(discovered.get("sessions") or [])
    k = max(1, int(max_streams))
    # Always build a full horizon ladder so a sparse GPT grid cannot starve
    # the board down to one chunk.
    slots = build_slot_ladders(
        sessions,
        root=root,
        horizon_hours=horizon_hours,
        slot_minutes=slot_minutes,
        top_n=top_n,
        max_streams=k,
    )
    used_gpt_slots = False
    gpt_overlay_n = 0
    try:
        from .schedule_research import (
            gpt_slots_for_board,
            load_research,
            validate_research,
        )

        research = load_research(root) or {}
        # Re-validate coverage so a stale 1-slot briefing cannot overlay.
        rh = int(
            (research or {}).get("horizon_hours")
            or research_horizon_hours
            or 12
        )
        checked = (
            validate_research(research, horizon_hours=rh) if research else {"ok": False}
        )
        if checked.get("ok") and checked.get("slots"):
            gpt_slots = gpt_slots_for_board(checked, max_streams=k)
            slots, gpt_overlay_n = overlay_gpt_slots(
                slots,
                gpt_slots,
                max_streams=max_streams,
                top_n=top_n,
            )
            used_gpt_slots = gpt_overlay_n > 0
    except Exception:
        used_gpt_slots = False
        gpt_overlay_n = 0
    chunks = chunks_from_checkpoint_a(slots, max_streams=k)
    local = _now_et()
    now_slot = next(
        (
            s
            for s in slots
            if _parse_utc(s.get("start_et"))
            and _parse_utc(s.get("end_et"))
            and _parse_utc(s["start_et"]).astimezone(ET)
            <= local
            < _parse_utc(s["end_et"]).astimezone(ET)
        ),
        slots[0] if slots else None,
    )
    # Flat "sessions" = current slot top (select bias + back-compat).
    top_now = list((now_slot or {}).get("top") or [])
    dual_now = list((now_slot or {}).get("dual_pack") or [])
    out = {
        "ok": True,
        "checkpoint": "A_done",
        "checked_utc": _now_utc().isoformat(),
        "local_et": discovered.get("local_et"),
        "horizon_hours": horizon_hours,
        "horizon_end_et": discovered.get("horizon_end_et"),
        "slot_minutes": int(slot_minutes),
        "top_per_slot": int(top_n),
        "max_streams": k,
        "formula": (
            f"Full {int(slot_minutes)}m ladders from listings; "
            f"GPT overlay on {gpt_overlay_n} slot(s); "
            f"dual_pack = first {k} distinct openable (skip same program)"
            if used_gpt_slots
            else (
                f"Every {int(slot_minutes)}m → top {int(top_n)} by published audience; "
                f"dual_pack = best {k} distinct channels."
            )
        ),
        "gpt_overlay_n": gpt_overlay_n,
        "research": research_note,
        "sources": discovered.get("sources"),
        "discovered_n": discovered.get("n"),
        "slot_count": len(slots),
        "chunk_count": len(chunks),
        "slots": slots,
        "chunks": chunks,
        "now_slot": now_slot,
        "sessions": top_now,
        "dual_pack_now": dual_now,
        "top_n": len(top_now),
    }
    path = indexes_dir(root) / "demand_sessions.json"
    try:
        # Compact write: full slots can be large — keep all for board iterate.
        path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
        out["path"] = str(path)
    except Exception:
        pass
    # Human skim board
    try:
        md = indexes_dir(root) / "DEMAND_SLOTS.md"
        lines = [
            f"# Demand slots (top {top_n} / {slot_minutes}m)",
            f"Built {_now_utc().isoformat()} · horizon {horizon_hours}h · "
            f"{discovered.get('n')} sessions",
            "",
        ]
        for sl in slots[: min(48, len(slots))]:  # first 24h skim at 30m
            end_dt = _parse_utc(sl.get("end_et"))
            end_lbl = end_dt.astimezone(ET).strftime("%H:%M") if end_dt else ""
            lines.append(f"## {sl.get('label')}–{end_lbl}")
            if not sl.get("top"):
                lines.append("- _(no mapped sessions)_")
            pack = sl.get("dual_pack") or []
            if pack:
                lines.append(
                    "- **dual:** "
                    + " + ".join(
                        f"`{p.get('channel_id')}` (~{p.get('expected_viewers_m')}M)"
                        for p in pack
                    )
                )
            for s in sl.get("top") or []:
                vm = s.get("expected_viewers_m")
                vm_s = f"~{vm:.1f}M" if isinstance(vm, (int, float)) else "?"
                fill = " fill" if s.get("fill") else ""
                open_s = "" if s.get("openable", True) else " [not openable]"
                lines.append(
                    f"- **#{s.get('rank')}** {vm_s} `{s.get('channel_id')}` — {s.get('title')} "
                    f"({s.get('roi_band')}{fill}){open_s}"
                )
            lines.append("")
        md.write_text("\n".join(lines), encoding="utf-8")
        out["board_md"] = str(md)
    except Exception:
        pass
    return out


def sessions_for_now(
    ranked: list[dict[str, Any]] | None = None,
    *,
    root: Path | None = None,
    within_hours: float = 3.0,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Current 30m slot top — what select should prefer right now."""
    if ranked is not None:
        return list(ranked)[:limit]
    out = rank_valuable_sessions(root=root)
    top = list((out.get("now_slot") or {}).get("top") or out.get("sessions") or [])
    return top[:limit]
