"""LLM+web schedule research — builder cron only (not desk / open-model).

Call 1 BRIEFING gathers what's on + who watches for the next 48h.
Writes indexes/schedule_research.json (+ jsonl audit). Fail-open: never
blocks revise_schedule. Desk only consumes the published board.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ensure_data_layout
from .coverage_farm import ROI_LADDER, indexes_dir

ET = ZoneInfo("America/New_York")

RESEARCH_NAME = "schedule_research.json"
RESEARCH_SESSIONS_NAME = "research_sessions.json"
RESEARCH_LOG = "schedule_research.jsonl"
RESEARCH_RAW_NAME = "schedule_research_raw.json"
RESEARCH_REJECTED_NAME = "schedule_research_rejected.json"
CACHE_MAX_AGE_H = 3.0
DEFAULT_MODEL = os.environ.get("OPENAI_MODEL") or "gpt-6.2-astra"
OPENAI_RESPONSES = "https://api.openai.com/v1/responses"
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
# Research grid: one call = every 30m for horizon × top_per_slot by label value.
DEFAULT_RESEARCH_HORIZON_H = 48
DEFAULT_SLOT_MINUTES = 30
DEFAULT_TOP_PER_SLOT = 5
# Spelling only. Any other channel name is kept.
_CHANNEL_ALIAS: dict[str, str] = {
    "CBS": "CBS",
    "NBC": "NBC",
    "FOX": "FOX",
    "ABC": "ABC",
    "ESPN": "ESPN",
    "ESPN2": "ESPN2",
    "ESPN 2": "ESPN2",
    "FOX NEWS": "FOX News",
    "FOXNEWS": "FOX News",
    "FOX_NEWS": "FOX News",
    "FOX_NEWS_US": "FOX News",
    "CNN": "CNN",
    "CNN_US": "CNN",
    "TNT": "TNT",
    "TNT_US": "TNT",
    "FS1": "FS1",
    "MSNBC": "MSNBC",
    "MSNBC_US": "MSNBC",
}


def normalize_research_channel(channel_id: Any) -> str | None:
    """Trim a channel name. Known spellings collapse. Blank is dropped."""
    raw = str(channel_id or "").strip()
    if not raw:
        return None
    key = raw.upper().replace("_", " ").replace("-", " ")
    key = " ".join(key.split())
    if key in _CHANNEL_ALIAS:
        return _CHANNEL_ALIAS[key]
    return raw


def search_targets_for(now_et: str | datetime | None = None) -> list[str]:
    """Date-stamped web_search queries — avoid generic 'tonight' sports bias."""
    clock: datetime | None = None
    if isinstance(now_et, datetime):
        clock = now_et.astimezone(ET) if now_et.tzinfo else now_et.replace(tzinfo=ET)
    elif now_et:
        try:
            clock = datetime.fromisoformat(str(now_et))
            if clock.tzinfo is None:
                clock = clock.replace(tzinfo=ET)
            clock = clock.astimezone(ET)
        except ValueError:
            clock = None
    if clock is None:
        clock = datetime.now(tz=ET)
    day = clock.strftime("%A")
    date_s = clock.strftime("%Y-%m-%d")
    pretty = clock.strftime("%b %d %Y")
    return [
        f"US TV schedule next 48 hours from {date_s} broadcast cable networks",
        f"biggest US linear TV audiences {pretty} {day} sports news entertainment",
        f"live NFL NBA CFB awards competition shows on national TV {date_s}",
    ]

# GPT owns the half-hour top-Z grid. Python only schema-checks.
_TOP_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "rank",
        "title",
        "channel_id",
        "expected_viewers_m",
        "nielsen_viewers_m",
        "nielsen_basis",
        "sources",
        "parents",
        "guide_row",
    ],
    "properties": {
        "rank": {"type": "integer"},
        "title": {"type": "string"},
        "channel_id": {"type": "string"},
        "expected_viewers_m": {"type": "number"},
        "nielsen_viewers_m": {"type": ["number", "null"]},
        "nielsen_basis": {
            "type": "string",
            "description": "same_telecast | series_avg | timeslot_avg | none",
        },
        "sources": {"type": "array", "items": {"type": "string"}},
        "parents": {
            "type": "array",
            "minItems": 1,
            "maxItems": 5,
            "items": {"type": "string"},
            "description": "Streamers guide parents to open, in try order.",
        },
        "guide_row": {
            "type": "string",
            "description": "Row label to select inside the first parent that opens.",
        },
    },
}

_SLOT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["start_et", "end_et", "top"],
    "properties": {
        "start_et": {"type": "string"},
        "end_et": {"type": "string"},
        "top": {"type": "array", "items": _TOP_ITEM_SCHEMA},
    },
}

BRIEFING_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "researched_utc",
        "horizon_hours",
        "slot_minutes",
        "top_per_slot",
        "now_et",
        "slots",
        "notes",
    ],
    "properties": {
        "researched_utc": {"type": "string"},
        "horizon_hours": {"type": "integer"},
        "slot_minutes": {"type": "integer"},
        "top_per_slot": {"type": "integer"},
        "now_et": {"type": "string"},
        "slots": {"type": "array", "items": _SLOT_SCHEMA},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_et() -> datetime:
    return datetime.now(ET)


def parse_as_of(value: str | datetime | None) -> datetime | None:
    """Parse an audit clock. Naive ISO is America/New_York. None → live wall clock."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ET)
        return dt.astimezone(ET)
    raw = str(value).strip()
    if not raw:
        return None
    # Allow "2026-11-26 12:30" or "2026-11-26T12:30:00-05:00"
    cleaned = raw.replace(" ", "T", 1) if " " in raw and "T" not in raw else raw
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"as_of must be ISO datetime (got {raw!r}); "
            "example: 2026-11-26T12:30:00-05:00"
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    return dt.astimezone(ET)


def resolve_now(as_of: str | datetime | None = None) -> tuple[datetime, bool]:
    """Return (now_et, injected). Env OHUSH_AS_OF works when as_of is omitted."""
    if as_of is None:
        env = (os.environ.get("OHUSH_AS_OF") or "").strip()
        as_of = env or None
    injected = as_of is not None
    now = parse_as_of(as_of) if injected else _now_et()
    assert now is not None
    return now, injected


def research_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / RESEARCH_NAME


def research_sessions_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / RESEARCH_SESSIONS_NAME


def research_log_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / RESEARCH_LOG


def _append_log(root: Path, row: dict[str, Any]) -> None:
    path = research_log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def load_research(root: Path | None = None) -> dict[str, Any] | None:
    path = research_path(root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def research_is_fresh(
    data: dict[str, Any] | None, *, max_age_h: float = CACHE_MAX_AGE_H
) -> bool:
    if not data:
        return False
    raw = str(data.get("researched_utc") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return (_now_utc() - dt.astimezone(timezone.utc)) < timedelta(hours=max_age_h)


def _http_urls(sources: Any) -> list[str]:
    out: list[str] = []
    if isinstance(sources, str):
        sources = [sources]
    for item in sources or []:
        text = str(item or "").strip()
        if _URL_RE.match(text) and text not in out:
            out.append(text)
    return out[:8]


def empty_research(*, why: str, horizon_hours: int = DEFAULT_RESEARCH_HORIZON_H) -> dict[str, Any]:
    return {
        "version": 1,
        "ok": False,
        "source": "empty",
        "why": why,
        "violations": [why],
        "researched_utc": _now_utc().isoformat(),
        "horizon_hours": int(horizon_hours),
        "slot_minutes": DEFAULT_SLOT_MINUTES,
        "top_per_slot": DEFAULT_TOP_PER_SLOT,
        "now_et": _now_et().isoformat(),
        "slots": [],
        "notes": [why],
    }


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def schema_violations(raw: Any, schema: dict[str, Any] | None = None) -> list[str]:
    """Return human paths where ``raw`` fails BRIEFING_JSON_SCHEMA. No rewriting."""
    schema = schema or BRIEFING_JSON_SCHEMA
    out: list[str] = []

    def walk(node: Any, sch: dict[str, Any], path: str) -> None:
        t = sch.get("type")
        if t and not _type_ok(node, str(t)):
            out.append(f"{path}: expected {t}, got {type(node).__name__}")
            return
        if t == "object" and isinstance(node, dict):
            required = list(sch.get("required") or [])
            for key in required:
                if key not in node:
                    out.append(f"{path}.{key}: missing required")
            # OpenAI strict schema still forbids extras on the wire.
            # Our checker only flags missing/wrong types — not local metadata keys.
            props = sch.get("properties") or {}
            for key, child_sch in props.items():
                if key in node:
                    walk(node[key], child_sch, f"{path}.{key}")
        elif t == "array" and isinstance(node, list):
            item_sch = sch.get("items")
            if isinstance(item_sch, dict):
                for i, item in enumerate(node):
                    walk(item, item_sch, f"{path}[{i}]")

    if not isinstance(raw, dict):
        return ["$: expected object"]
    walk(raw, schema, "$")
    return out[:80]


def expected_slot_count(horizon_hours: int, slot_minutes: int = DEFAULT_SLOT_MINUTES) -> int:
    return max(1, (int(horizon_hours) * 60) // max(1, int(slot_minutes)))


def min_slot_count(horizon_hours: int, slot_minutes: int = DEFAULT_SLOT_MINUTES) -> int:
    """Reject sparse grids that would starve the board (need most half-hours)."""
    expected = expected_slot_count(horizon_hours, slot_minutes)
    if expected <= 4:
        return expected
    return max(4, int(expected * 0.75))


def coverage_violations(raw: dict[str, Any]) -> list[str]:
    """Catch empty grids, short tops, bad ranks, and duplicate channels."""
    out: list[str] = []
    horizon = int(raw.get("horizon_hours") or DEFAULT_RESEARCH_HORIZON_H)
    slot_min = int(raw.get("slot_minutes") or DEFAULT_SLOT_MINUTES)
    top_n = int(raw.get("top_per_slot") or DEFAULT_TOP_PER_SLOT)
    slots = raw.get("slots") if isinstance(raw.get("slots"), list) else []
    need = min_slot_count(horizon, slot_min)
    if len(slots) < need:
        out.append(
            f"$.slots: need>={need} half-hours for {horizon}h/{slot_min}m, got {len(slots)}"
        )
    for i, sl in enumerate(slots):
        if not isinstance(sl, dict):
            continue
        top = [r for r in (sl.get("top") or []) if isinstance(r, dict)]
        if not top:
            out.append(f"$.slots[{i}].top: empty")
        elif len(top) < top_n and i < 4:
            out.append(
                f"$.slots[{i}].top: need {top_n} rows in the current hours, got {len(top)}"
            )
        seen_ch: set[str] = set()
        prev_viewers: float | None = None
        for j, row in enumerate(top):
            cid_raw = str(row.get("channel_id") or "")
            cid = normalize_research_channel(cid_raw)
            if cid is None:
                out.append(
                    f"$.slots[{i}].top[{j}].channel_id: missing"
                )
            elif cid in seen_ch:
                out.append(
                    f"$.slots[{i}].top[{j}].channel_id: duplicate {cid} in slot"
                )
            else:
                seen_ch.add(cid)
            parents = [
                str(p).strip()
                for p in (row.get("parents") or [])
                if str(p).strip()
            ]
            if not parents:
                out.append(f"$.slots[{i}].top[{j}].parents: need 1 to 5 guide parents")
            elif len(parents) > 5:
                out.append(f"$.slots[{i}].top[{j}].parents: at most 5")
            try:
                viewers = float(row.get("expected_viewers_m"))
            except (TypeError, ValueError):
                viewers = None
            if viewers is not None and prev_viewers is not None and viewers > prev_viewers + 1e-6:
                out.append(
                    f"$.slots[{i}].top[{j}].expected_viewers_m: "
                    f"{viewers} > prior {prev_viewers} (must be non-increasing)"
                )
            if viewers is not None:
                prev_viewers = viewers
    return out[:60]


def normalize_briefing(raw: dict[str, Any]) -> dict[str, Any]:
    """Repair GPT mess: one channel, sort viewers. Keep every named channel."""
    out = dict(raw)
    top_n = int(out.get("top_per_slot") or DEFAULT_TOP_PER_SLOT)
    out["top_per_slot"] = top_n
    slots_out: list[dict[str, Any]] = []
    for sl in out.get("slots") or []:
        if not isinstance(sl, dict):
            continue
        best: dict[str, dict[str, Any]] = {}
        for row in sl.get("top") or []:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            cid = normalize_research_channel(row.get("channel_id"))
            if cid is None:
                continue
            try:
                viewers = float(row.get("expected_viewers_m"))
            except (TypeError, ValueError):
                viewers = 0.0
            try:
                nielsen = row.get("nielsen_viewers_m")
                nielsen_f = float(nielsen) if nielsen is not None else None
            except (TypeError, ValueError):
                nielsen_f = None
            # Rank / dedupe on expected_viewers_m (label value). Nielsen is metadata.
            score = viewers
            prev = best.get(cid)
            prev_score = (
                float(prev.get("expected_viewers_m") or 0) if prev is not None else None
            )
            if prev is None or score > (prev_score or 0):
                item = dict(row)
                item["channel_id"] = cid
                item["title"] = title
                item["expected_viewers_m"] = viewers
                item["nielsen_viewers_m"] = nielsen_f
                item["nielsen_basis"] = str(row.get("nielsen_basis") or "none")
                if nielsen_f is None:
                    item["nielsen_basis"] = "none"
                src = row.get("sources")
                item["sources"] = list(src) if isinstance(src, list) else []
                parents: list[str] = []
                for raw_parent in row.get("parents") or []:
                    name = str(raw_parent or "").strip()
                    if name and name not in parents:
                        parents.append(name)
                    if len(parents) == 5:
                        break
                item["parents"] = parents
                item["guide_row"] = str(row.get("guide_row") or title).strip()
                best[cid] = item

        ranked = sorted(
            best.values(), key=lambda r: -float(r.get("expected_viewers_m") or 0)
        )
        ranked = ranked[:top_n]
        for i, item in enumerate(ranked):
            item["rank"] = i + 1
        slot = dict(sl)
        slot["top"] = ranked
        slots_out.append(slot)
    out["slots"] = slots_out
    out["normalized"] = True
    return out


def validate_research(raw: Any, *, horizon_hours: int = 48) -> dict[str, Any]:
    """Normalize then schema + coverage checks."""
    if not isinstance(raw, dict):
        empty = empty_research(why="not_a_dict", horizon_hours=horizon_hours)
        return empty
    normalized = normalize_briefing(raw)
    violations = schema_violations(normalized) + coverage_violations(normalized)
    out = dict(normalized)
    out["version"] = 1
    out["source"] = str(raw.get("source") or normalized.get("source") or "llm")
    out["call"] = raw.get("call") or "briefing"
    out["violations"] = violations
    out["ok"] = len(violations) == 0
    out["n_slots"] = (
        len(normalized.get("slots") or [])
        if isinstance(normalized.get("slots"), list)
        else 0
    )
    if "horizon_hours" not in out:
        out["horizon_hours"] = int(horizon_hours)
    if violations:
        out["why"] = "schema_violation"
    return out


def _system_prompt() -> str:
    """One-call grid brief. JSON shape is the API schema, not this text."""
    return (
        "US linear TV grid researcher. Use web_search. JSON only (schema fixed).\n"
        "\n"
        "One response covers the full horizon: every 30-minute ET start_et, "
        "return exactly top_per_slot rows for programs ON AIR in that window, "
        "ranked 1..N by label value for speech/audio capture — prefer live "
        "sports, live awards/competition, then big-audience entertainment and "
        "dense talk/news; deprioritize thin overnight filler. One channel per "
        "row; channel_id is the network or service airing that show, "
        "including a streaming service; title = what that "
        "channel airs in that window.\n"
        "\n"
        "expected_viewers_m = your value score in millions-of-viewers terms "
        "(drives rank). nielsen_viewers_m / nielsen_basis = optional published "
        "Nielsen when you already have it (same_telecast | series_avg | "
        "timeslot_avg + https URL); else null / none — do not hunt Nielsen or "
        "let missing Nielsen change rank. Emit ALL start_et slots in one call.\n"
    )


def _slot_starts(now_et: str, *, horizon_hours: int, slot_minutes: int) -> list[str]:
    """Exact half-hour starts the model must fill — removes 'how many slots?' ambiguity."""
    try:
        now = datetime.fromisoformat(now_et)
    except ValueError:
        now = _now_et()
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    now = now.astimezone(ET)
    minute = 0 if now.minute < 30 else 30
    cursor = now.replace(minute=minute, second=0, microsecond=0)
    if cursor > now:
        cursor -= timedelta(minutes=int(slot_minutes))
    n = expected_slot_count(horizon_hours, slot_minutes)
    out: list[str] = []
    step = timedelta(minutes=int(slot_minutes))
    for _ in range(n):
        out.append(cursor.isoformat())
        cursor += step
    return out


def _user_prompt(ctx: dict[str, Any]) -> str:
    horizon = int(ctx.get("horizon_hours") or DEFAULT_RESEARCH_HORIZON_H)
    now_et = str(ctx.get("now_et") or "")
    top_n = int(ctx.get("top_per_slot") or DEFAULT_TOP_PER_SLOT)
    slot_min = int(ctx.get("slot_minutes") or DEFAULT_SLOT_MINUTES)
    targets = list(ctx.get("search_targets") or search_targets_for(now_et))
    starts = _slot_starts(now_et, horizon_hours=horizon, slot_minutes=slot_min)
    try:
        day_name = datetime.fromisoformat(now_et).astimezone(ET).strftime("%A")
        date_s = datetime.fromisoformat(now_et).astimezone(ET).strftime("%Y-%m-%d")
    except ValueError:
        day_name = ""
        date_s = ""
    first = starts[0] if starts else now_et
    last = starts[-1] if starts else now_et
    return (
        f"now_et: {now_et} ({day_name} {date_s} ET)\n"
        f"horizon_hours: {horizon}\n"
        f"slot_minutes: {slot_min}\n"
        f"top_per_slot: {top_n}\n"
        f"One JSON, one call: emit all {len(starts)} half-hour slots "
        f"from {first} through {last} (step +{slot_min}m). "
        f"Each slot.top has exactly {top_n} rows, ranked by label value "
        f"(expected_viewers_m), not by hunting Nielsen.\n"
        "parents: 1 to 5 Streamers rail parents to try, in order. "
        "Prime or Amazon starts with AMAZON SPORTS. A local ABC, CBS, NBC, "
        "or FOX show uses US ABC SECTION, US CBS SECTION, US NBC SECTION, "
        "or US FOX SECTION. guide_row is the row to select inside that "
        "parent, such as AMZN 38, or the show title when the row is the show.\n"
        "Search:\n"
        + "\n".join(f"- {t}" for t in targets)
    )


def listings_grid_digest(
    root: Path | None,
    *,
    horizon_hours: int,
    limit: int = 70,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Compact guide rows for the one briefing call. Empty on any fetch miss."""
    try:
        from .listings_enrich import fetch_listings

        days = max(2, (int(horizon_hours) + 23) // 24)
        cache = fetch_listings(root, days=days, force=False)
    except Exception:
        return []
    clock = (now or _now_et()).astimezone(ET)
    horizon_end = clock + timedelta(hours=int(horizon_hours))
    rows: list[dict[str, Any]] = []
    for ev in cache.get("events") or []:
        if not isinstance(ev, dict):
            continue
        raw_start = str(ev.get("start_utc") or "")
        try:
            start = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        start_et = start.astimezone(ET)
        if start_et > horizon_end or start_et + timedelta(hours=4) < clock:
            continue
        title = str(ev.get("title") or "").strip()
        if not title:
            continue
        try:
            runtime = int(ev.get("runtime_min") or 0)
        except (TypeError, ValueError):
            runtime = 0
        rows.append(
            {
                "title": title[:80],
                "network": str(ev.get("network") or "")[:40],
                "start_et": start_et.isoformat(),
                "runtime_min": runtime,
            }
        )
    rows.sort(key=lambda r: str(r.get("start_et") or ""))
    return rows[: max(1, int(limit))]


def _build_context(
    root: Path,
    *,
    horizon_hours: int,
    now: datetime | None = None,
    as_of_injected: bool = False,
    include_listings_grid: bool = False,
    top_per_slot: int = DEFAULT_TOP_PER_SLOT,
) -> dict[str, Any]:
    clock = (now or _now_et()).astimezone(ET)
    ctx: dict[str, Any] = {
        "now_et": clock.isoformat(),
        "wall_clock_et": _now_et().isoformat(),
        "as_of_injected": bool(as_of_injected),
        "horizon_hours": int(horizon_hours),
        "slot_minutes": DEFAULT_SLOT_MINUTES,
        "top_per_slot": int(top_per_slot),
        "search_targets": search_targets_for(clock),
        "roi_ladder": list(ROI_LADDER),
        "gaps": [],
    }
    if include_listings_grid:
        ctx["listings_grid"] = listings_grid_digest(
            root, horizon_hours=horizon_hours, now=clock
        )
    return ctx


def dump_briefing_prompts(
    ctx: dict[str, Any],
    *,
    root: Path | None = None,
    tag: str | None = None,
) -> dict[str, str]:
    """Write system/user prompts under work/ for as-of audits."""
    root = ensure_data_layout(root)
    system_text = _system_prompt().replace(
        "{horizon}", str(ctx.get("horizon_hours") or 48)
    )
    user_text = _user_prompt(ctx)
    stamp = (tag or "live").replace(":", "").replace("+", "p")
    stamp = re.sub(r"[^0-9A-Za-z._-]+", "_", stamp)[:48] or "live"
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    path = work / f"schedule_prompt_{stamp}.txt"
    path.write_text(
        (
            f"# as_of_injected={ctx.get('as_of_injected')}\n"
            f"# now_et={ctx.get('now_et')}\n"
            f"# wall_clock_et={ctx.get('wall_clock_et')}\n"
            f"# horizon_hours={ctx.get('horizon_hours')}\n"
            f"# listings_grid_n={len(ctx.get('listings_grid') or [])}\n\n"
            "===== SYSTEM =====\n"
            f"{system_text}\n\n"
            "===== USER =====\n"
            f"{user_text}\n"
        ),
        encoding="utf-8",
    )
    return {
        "system_prompt": system_text,
        "user_prompt": user_text,
        "prompt_path": str(path),
    }


def build_briefing_context(
    *,
    root: Path | None = None,
    horizon_hours: int = 48,
    as_of: str | datetime | None = None,
) -> dict[str, Any]:
    """Public helper: context + prompts for any injected clock (no OpenAI call)."""
    root = ensure_data_layout(root)
    now, injected = resolve_now(as_of)
    ctx = _build_context(
        root,
        horizon_hours=horizon_hours,
        now=now,
        as_of_injected=injected,
        include_listings_grid=True,
    )
    dumped = dump_briefing_prompts(
        ctx,
        root=root,
        tag=now.strftime("%Y%m%dT%H%M%S%z") if injected else "live",
    )
    return {**ctx, **dumped}


def _extract_json_object(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _responses_output_text(payload: dict[str, Any]) -> str:
    """Pull assistant text from OpenAI Responses API body."""
    if isinstance(payload.get("output_text"), str) and payload["output_text"].strip():
        return payload["output_text"]
    chunks: list[str] = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") in {"output_text", "text"} and part.get("text"):
                chunks.append(str(part["text"]))
    return "\n".join(chunks).strip()


def _post_responses(
    body: dict[str, Any], *, api_key: str, timeout: float
) -> dict[str, Any]:
    req = urllib.request.Request(
        OPENAI_RESPONSES,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "ohush-schedule-research/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:2000]
        return {"ok": False, "error": f"http_{exc.code}", "detail": err_body}
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(raw, dict):
        return {"ok": False, "error": "bad_body"}
    return {"ok": True, "raw": raw}


def call_briefing_openai(
    ctx: dict[str, Any],
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """One call: web search plus a JSON schema, programs for the horizon."""
    system_text = _system_prompt().replace(
        "{horizon}", str(ctx.get("horizon_hours") or 48)
    )
    user_text = _user_prompt(ctx)
    body: dict[str, Any] = {
        "model": model,
        "tools": [{"type": "web_search"}],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "schedule_briefing",
                "strict": True,
                "schema": BRIEFING_JSON_SCHEMA,
            }
        },
        "input": [
            {
                "role": "system",
                "content": [{"type": "input_text", "text": system_text}],
            },
            {
                "role": "user",
                "content": [{"type": "input_text", "text": user_text}],
            },
        ],
    }
    # GPT-6 reasoning models: medium effort for a full 48h grid.
    if str(model).startswith("gpt-6") or str(model).startswith("gpt-5"):
        body["reasoning"] = {"effort": "medium"}
    posted = _post_responses(body, api_key=api_key, timeout=timeout)
    schema_fallback = False
    detail = str(posted.get("detail") or "")
    if (
        not posted.get("ok")
        and str(posted.get("error") or "").startswith("http_4")
        and any(tok in detail.lower() for tok in ("schema", "text.format", "json_schema"))
    ):
        # Hosted web search and strict schema sometimes refuse to combine.
        # The prompt still demands JSON. One retry, then stop.
        loose = dict(body)
        loose.pop("text", None)
        posted = _post_responses(loose, api_key=api_key, timeout=timeout)
        schema_fallback = True
    if not posted.get("ok"):
        return {
            "ok": False,
            "error": posted.get("error"),
            "detail": posted.get("detail"),
            "model": model,
            "schema_fallback": schema_fallback,
            "system_prompt": system_text,
            "user_prompt": user_text,
        }
    raw = posted.get("raw") or {}
    text = _responses_output_text(raw)
    parsed = _extract_json_object(text)
    response_id = raw.get("id")
    if not parsed:
        return {
            "ok": False,
            "error": "no_json",
            "model": model,
            "raw_text": text or "",
            "raw_text_head": (text or "")[:1500],
            "response_id": response_id,
            "schema_fallback": schema_fallback,
            "system_prompt": system_text,
            "user_prompt": user_text,
        }
    parsed["source"] = "openai_responses"
    parsed["model"] = model
    parsed["call"] = "briefing"
    # The model's own clock is not the cache clock.
    parsed["researched_utc"] = _now_utc().isoformat().replace("+00:00", "Z")
    parsed["horizon_hours"] = int(
        parsed.get("horizon_hours") or ctx.get("horizon_hours") or 48
    )
    return {
        "ok": True,
        "parsed": parsed,
        "model": model,
        "raw_text": text,
        "raw_text_len": len(text),
        "response_id": response_id,
        "schema_fallback": schema_fallback,
        "system_prompt": system_text,
        "user_prompt": user_text,
    }


def thanksgiving_week_fixture(*, now: datetime | None = None) -> dict[str, Any]:
    """Removed. Kept as empty stub so old imports do not invent holiday matchups."""
    del now
    return empty_research(why="fixture_removed", horizon_hours=48)


def events_to_sessions(research: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten GPT slot tops into session rows (no re-rank)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sl in research.get("slots") or []:
        if not isinstance(sl, dict):
            continue
        try:
            start = datetime.fromisoformat(str(sl.get("start_et")))
            end = datetime.fromisoformat(str(sl.get("end_et")))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=ET)
        if end.tzinfo is None:
            end = end.replace(tzinfo=ET)
        for ev in sl.get("top") or []:
            if not isinstance(ev, dict):
                continue
            cid = str(ev.get("channel_id") or "").upper()
            title = str(ev.get("title") or cid)
            if not cid or not title:
                continue
            key = f"{cid}|{title}|{start.isoformat()}"
            if key in seen:
                continue
            seen.add(key)
            sid = (
                f"llm_{cid}_{start.astimezone(timezone.utc).strftime('%Y%m%dT%H%M')}_"
                f"{re.sub(r'[^a-z0-9]+', '', title.lower())[:24]}"
            )
            out.append(
                {
                    "session_id": sid,
                    "title": title,
                    "channel_id": cid,
                    "start_et": start.astimezone(ET).isoformat(),
                    "end_et": end.astimezone(ET).isoformat(),
                    "start_utc": start.astimezone(timezone.utc).isoformat(),
                    "end_utc": end.astimezone(timezone.utc).isoformat(),
                    "roi_band": "llm_slot",
                    "source": "llm_research",
                    "expected_viewers_m": ev.get("expected_viewers_m"),
                    "confidence": ev.get("confidence"),
                    "why": ev.get("why"),
                    "preempt": bool(ev.get("preempt")),
                    "search_query": title,
                    "rank": ev.get("rank"),
                    "parents": list(ev.get("parents") or []),
                    "guide_row": str(ev.get("guide_row") or ""),
                }
            )
    return out


def gpt_slots_for_board(
    research: dict[str, Any],
    *,
    max_streams: int = 2,
) -> list[dict[str, Any]]:
    """Pass GPT slots through for the board. No audience re-rank — order is GPT's."""
    from .demand_sessions import dual_pack, stamp_openability

    k = max(1, int(max_streams))
    out: list[dict[str, Any]] = []
    for sl in research.get("slots") or []:
        if not isinstance(sl, dict):
            continue
        start_et = str(sl.get("start_et") or "")
        end_et = str(sl.get("end_et") or "")
        if not start_et or not end_et:
            continue
        top: list[dict[str, Any]] = []
        for i, row in enumerate(sl.get("top") or []):
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item["source"] = "llm_research"
            if "rank" not in item:
                item["rank"] = i + 1
            top.append(stamp_openability(item))
        pack = dual_pack(top, k=k)
        label = ""
        try:
            st = datetime.fromisoformat(start_et)
            if st.tzinfo is None:
                st = st.replace(tzinfo=ET)
            label = st.astimezone(ET).strftime("%a %H:%M")
        except ValueError:
            label = start_et[:16]
        out.append(
            {
                "start_et": start_et,
                "end_et": end_et,
                "label": label,
                "top": top,
                "dual_pack": pack,
                "from_gpt": True,
                "n_top": len(top),
            }
        )
    return out


def merge_viewer_overrides(research: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Merge LLM viewer_overrides into viewer_trends.json (prepend needles)."""
    from .viewer_trends import load_trends, save_trends

    root = ensure_data_layout(root)
    base = load_trends(root)
    title_trends = [dict(r) for r in (base.get("title_trends") or [])]
    existing_needles = {
        tuple(str(n).lower() for n in (r.get("needles") or [])) for r in title_trends
    }
    added = 0
    for row in research.get("viewer_overrides") or []:
        if not _http_urls(row.get("sources")):
            continue
        needles = tuple(str(n).lower() for n in (row.get("needles") or []) if n)
        if not needles or needles in existing_needles:
            # Update viewers if needle set overlaps heavily.
            for tr in title_trends:
                tr_n = {str(n).lower() for n in (tr.get("needles") or [])}
                if tr_n & set(needles):
                    tr["expected_viewers_m"] = float(row.get("expected_viewers_m") or 0)
                    tr["source"] = "llm_research"
                    tr["note"] = row.get("note") or tr.get("note")
                    tr["enriched_utc"] = _now_utc().isoformat()
                    if row.get("band"):
                        tr["band"] = row["band"]
                    added += 1
                    break
            continue
        title_trends.insert(
            0,
            {
                "needles": list(needles),
                "expected_viewers_m": float(row.get("expected_viewers_m") or 0),
                "band": row.get("band") or "primetime_network",
                "source": "llm_research",
                "note": row.get("note") or "llm viewer override",
                "enriched_utc": _now_utc().isoformat(),
            },
        )
        existing_needles.add(needles)
        added += 1
    out = {
        **base,
        "title_trends": title_trends,
        "source": "seed+llm" if added else base.get("source") or "seed",
        "llm_overrides_applied": added,
        "llm_researched_utc": research.get("researched_utc"),
    }
    path = save_trends(out, root=root)
    return {"ok": True, "added": added, "path": str(path)}


def apply_dual_pack_hints(
    slots: list[dict[str, Any]],
    research: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Hints stay on the briefing. They do not move a seat ahead of a larger audience."""
    del research
    return list(slots or [])


def _parse_event_bounds(ev: dict[str, Any]) -> tuple[datetime, datetime] | None:
    try:
        st = datetime.fromisoformat(str(ev.get("start_et") or ""))
        en = datetime.fromisoformat(str(ev.get("end_et") or ""))
    except ValueError:
        return None
    if st.tzinfo is None:
        st = st.replace(tzinfo=ET)
    if en.tzinfo is None:
        en = en.replace(tzinfo=ET)
    return st.astimezone(ET), en.astimezone(ET)


def event_overlaps_local_day(ev: dict[str, Any], day: Any) -> bool:
    bounds = _parse_event_bounds(ev)
    if not bounds:
        return False
    st, en = bounds
    day_start = datetime(day.year, day.month, day.day, tzinfo=ET)
    return st < day_start + timedelta(days=1) and en > day_start


def events_cover_local_day(events: list[dict[str, Any]], day: Any) -> bool:
    return any(event_overlaps_local_day(ev, day) for ev in events)


def _channel_key(channel_id: Any) -> str:
    key = str(channel_id or "").strip().upper()
    try:
        from .demand_sessions import _NETWORK_ALIAS
    except Exception:
        return key
    return str(_NETWORK_ALIAS.get(key, key))


def _events_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    left = _parse_event_bounds(a)
    right = _parse_event_bounds(b)
    if not left or not right:
        return False
    return left[0] < right[1] and right[0] < left[1]


def events_cover_horizon(
    events: list[dict[str, Any]],
    now: datetime,
    horizon_hours: int,
) -> bool:
    """Today and a later day inside the horizon both have a program."""
    now = now.astimezone(ET)
    if not events_cover_local_day(events, now.date()):
        return False
    if int(horizon_hours) < 18:
        return True
    later = (now + timedelta(hours=min(24, int(horizon_hours) - 1))).date()
    if later <= now.date():
        later = now.date() + timedelta(days=1)
    later_start = datetime(later.year, later.month, later.day, tzinfo=ET)
    if later_start >= now + timedelta(hours=int(horizon_hours)):
        return True
    return events_cover_local_day(events, later)


def merge_holiday_fixture(
    research: dict[str, Any],
    *,
    now: datetime | None = None,
    horizon_hours: int = 48,
) -> dict[str, Any]:
    """No-op. Holiday fixtures and coverage rejects are gone — GPT output stands."""
    del now, horizon_hours
    out = dict(research)
    out["holiday_fixture_added"] = 0
    out["missed_today"] = False
    out["missed_horizon"] = False
    out["ok"] = True
    return out


def persist_raw_briefing(call: dict[str, Any], *, root: Path | None = None) -> str:
    """Keep the model text so a bad briefing can be diffed after the parse."""
    root = ensure_data_layout(root)
    path = indexes_dir(root) / RESEARCH_RAW_NAME
    payload = {
        "utc": _now_utc().isoformat(),
        "model": call.get("model"),
        "response_id": call.get("response_id"),
        "ok": bool(call.get("ok")),
        "error": call.get("error"),
        "schema_fallback": bool(call.get("schema_fallback")),
        "system_prompt": str(call.get("system_prompt") or "")[:50000],
        "user_prompt": str(call.get("user_prompt") or "")[:100000],
        "output_text": str(call.get("raw_text") or call.get("raw_text_head") or "")[:200000],
    }
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return str(path)


def _keep_prior_on_reject(
    validated: dict[str, Any],
    *,
    root: Path,
    prior: dict[str, Any] | None,
) -> bool:
    """A failed call must not erase the last briefing that still covers the horizon."""
    path = indexes_dir(root) / RESEARCH_REJECTED_NAME
    path.write_text(json.dumps(validated, indent=2, default=str), encoding="utf-8")
    if prior:
        prior_ok = validate_research(
            prior,
            horizon_hours=int(prior.get("horizon_hours") or DEFAULT_RESEARCH_HORIZON_H),
        )
        if prior_ok.get("ok"):
            return True
    persist_research(validated, root=root)
    return False


def persist_research(research: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    path = research_path(root)
    path.write_text(json.dumps(research, indent=2, default=str), encoding="utf-8")
    sp = research_sessions_path(root)
    # Failed / sparse briefings must not inject fake llm_research rows into ladders.
    if not research.get("ok"):
        sessions: list[dict[str, Any]] = []
        if sp.is_file():
            try:
                sp.unlink()
            except OSError:
                sp.write_text(
                    json.dumps({"version": 1, "n": 0, "sessions": []}, indent=2),
                    encoding="utf-8",
                )
        return {"path": str(path), "sessions_path": str(sp), "n_sessions": 0}
    sessions = events_to_sessions(research)
    sp.write_text(
        json.dumps(
            {
                "version": 1,
                "researched_utc": research.get("researched_utc"),
                "n": len(sessions),
                "sessions": sessions,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return {"path": str(path), "sessions_path": str(sp), "n_sessions": len(sessions)}


def run_schedule_research(
    *,
    root: Path | None = None,
    horizon_hours: int = DEFAULT_RESEARCH_HORIZON_H,
    force: bool = False,
    fixture: dict[str, Any] | Path | str | None = None,
    allow_fixture_fallback: bool = False,
    as_of: str | datetime | None = None,
    prompt_only: bool = False,
    top_per_slot: int = DEFAULT_TOP_PER_SLOT,
    include_listings_grid: bool = False,
    model: str | None = None,
) -> dict[str, Any]:
    """Call 1 entry — cache / OpenAI / explicit fixture only. No holiday invent.

    ``as_of`` injects NOW_ET for past/future audits.
    ``prompt_only`` dumps the prompts and returns without calling OpenAI or
    overwriting the live research artifact.
    Default: 48h × top 5 on ``gpt-6.2-astra`` (one call).
    """
    model_id = str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    del allow_fixture_fallback  # never invent a holiday slate
    root = ensure_data_layout(root)
    now, injected = resolve_now(as_of)
    # An injected clock is always a fresh audit — never serve the live cache.
    if injected:
        force = True
    prior = load_research(root)
    if (
        not force
        and not prompt_only
        and research_is_fresh(prior)
        and prior
        and prior.get("ok")
    ):
        note = {
            "ok": True,
            "cached": True,
            "researched_utc": prior.get("researched_utc"),
            "n_slots": prior.get("n_slots") or len(prior.get("slots") or []),
            "source": prior.get("source"),
        }
        _append_log(root, {"utc": _now_utc().isoformat(), "event": "cache_hit", **note})
        return {**note, "research": prior}

    ctx = _build_context(
        root,
        horizon_hours=horizon_hours,
        now=now,
        as_of_injected=injected,
        include_listings_grid=include_listings_grid,
        top_per_slot=top_per_slot,
    )
    dumped = dump_briefing_prompts(
        ctx,
        root=root,
        tag=now.strftime("%Y%m%dT%H%M%S%z") if injected else "live",
    )
    if prompt_only:
        _append_log(
            root,
            {
                "utc": _now_utc().isoformat(),
                "event": "prompt_only",
                "as_of_et": now.isoformat(),
                "as_of_injected": injected,
                "grid_n": len(ctx.get("listings_grid") or []),
                "prompt_path": dumped["prompt_path"],
            },
        )
        return {
            "ok": True,
            "cached": False,
            "prompt_only": True,
            "as_of_et": now.isoformat(),
            "as_of_injected": injected,
            "wall_clock_et": ctx.get("wall_clock_et"),
            "horizon_hours": int(horizon_hours),
            "grid_n": len(ctx.get("listings_grid") or []),
            "listings_grid": ctx.get("listings_grid") or [],
            **dumped,
        }

    raw_parsed: dict[str, Any] | None = None
    call_meta: dict[str, Any] = {
        "as_of_et": now.isoformat(),
        "as_of_injected": injected,
        "prompt_path": dumped["prompt_path"],
    }

    if fixture is not None:
        if isinstance(fixture, (str, Path)):
            raw_parsed = json.loads(Path(fixture).read_text(encoding="utf-8"))
            call_meta = {**call_meta, "via": "fixture_file", "path": str(fixture)}
        elif isinstance(fixture, dict):
            raw_parsed = dict(fixture)
            call_meta = {**call_meta, "via": "fixture_dict"}
    else:
        try:
            from .config import load_env_local

            load_env_local()
        except Exception:
            pass
        api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if api_key:
            call = call_briefing_openai(ctx, api_key=api_key, model=model_id)
            persist_raw_briefing(call, root=root)
            call_meta = {
                **call_meta,
                "via": "openai",
                "model": call.get("model"),
                "error": call.get("error"),
                "response_id": call.get("response_id"),
                "schema_fallback": bool(call.get("schema_fallback")),
                "grid_n": len(ctx.get("listings_grid") or []),
            }
            if call.get("ok") and isinstance(call.get("parsed"), dict):
                raw_parsed = call["parsed"]
            else:
                _append_log(
                    root,
                    {
                        "utc": _now_utc().isoformat(),
                        "event": "openai_fail",
                        **{
                            k: call.get(k)
                            for k in ("error", "detail", "model", "raw_text_head")
                        },
                    },
                )

    if not raw_parsed:
        empty = empty_research(why="no_llm", horizon_hours=horizon_hours)
        kept = _keep_prior_on_reject(empty, root=root, prior=prior)
        _append_log(
            root,
            {
                "utc": _now_utc().isoformat(),
                "event": "empty",
                "kept_prior": kept,
                **call_meta,
            },
        )
        return {
            "ok": False,
            "cached": False,
            "kept_prior": kept,
            "research": prior if kept and prior else empty,
            **call_meta,
        }

    validated = validate_research(raw_parsed, horizon_hours=horizon_hours)
    validated["call_meta"] = call_meta
    if injected:
        validated["as_of_et"] = now.isoformat()
        validated["as_of_injected"] = True
    if not validated.get("ok"):
        kept = _keep_prior_on_reject(validated, root=root, prior=prior)
        _append_log(
            root,
            {
                "utc": _now_utc().isoformat(),
                "event": "schema_violation",
                "violations": validated.get("violations") or [],
                "kept_prior": kept,
                **call_meta,
            },
        )
        return {
            "ok": False,
            "cached": False,
            "kept_prior": kept,
            "violations": validated.get("violations") or [],
            "research": prior if kept and prior else validated,
            "prompt_path": dumped["prompt_path"],
            **call_meta,
        }

    paths = persist_research(validated, root=root)
    out = {
        "ok": True,
        "cached": False,
        "research": validated,
        "violations": [],
        **paths,
        **call_meta,
        "n_slots": validated.get("n_slots"),
        "source": validated.get("source"),
        "researched_utc": validated.get("researched_utc"),
        "prompt_path": dumped["prompt_path"],
    }
    _append_log(
        root,
        {
            "utc": _now_utc().isoformat(),
            "event": "briefing_ok",
            "via": call_meta.get("via"),
            "n_slots": validated.get("n_slots"),
            "as_of_et": now.isoformat() if injected else None,
        },
    )
    return out


def load_research_sessions(root: Path | None = None) -> list[dict[str, Any]]:
    research = load_research(root) or {}
    # Coverage-fail briefings must not feed the seat ladder.
    checked = validate_research(
        research,
        horizon_hours=int(research.get("horizon_hours") or DEFAULT_RESEARCH_HORIZON_H),
    ) if research else {"ok": False}
    if not checked.get("ok"):
        return []
    path = research_sessions_path(root)
    if not path.is_file():
        return events_to_sessions(checked)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return events_to_sessions(checked)
    sessions = data.get("sessions") if isinstance(data, dict) else None
    return list(sessions) if isinstance(sessions, list) else []


def research_board_badge(root: Path | None = None) -> dict[str, Any]:
    data = load_research(root)
    if not data:
        return {"ok": False, "label": "Research: none"}
    ts = str(data.get("researched_utc") or "")
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ET)
        when = dt.strftime("%H:%M ET")
    except ValueError:
        when = "?"
    n = int(data.get("n_slots") or len(data.get("slots") or []))
    src = data.get("source") or "?"
    return {
        "ok": bool(data.get("ok")),
        "label": f"Research: {src} {when} · {n} slots",
        "researched_utc": data.get("researched_utc"),
        "n_slots": n,
        "source": src,
        "fresh": research_is_fresh(data),
        "violations": data.get("violations") or [],
    }
