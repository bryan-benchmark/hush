"""Canonical open identity — one correct pathway per recordable channel.

TV guide has many rows that *look* like ESPN (NCAA | ESPN, LAT: ESPN 2,
ESPN+ SECTION, MAX SPORTS ESPN, search "ESPN"). Only one is the national
linear we record: parent ``US SPORTS`` → child ``US: ESPN`` via route
``ESPN_US``. Same rule for FOX NEWS / CNN / TNT / ESPN 2.

This module is the database of that control surface:
- ``parents`` — every Streamers section from tv_groups (+ demote/recordable)
- ``open_targets`` — one row per correct open (parent + child + route)
- ``open_aliases`` — every token that must resolve to that target

Jobs may leave ``nav_route`` null. Resolve still returns the taught path.
Search is refused for any ``ban_search`` target.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

# Tokens that must NEVER open via search / ESPN+ / sibling packs.
BAN_SEARCH_ALIASES = (
    "ESPN",
    "ESPN_US",
    "ESPN2",
    "ESPN2_US",
    "ESPN 2",
    "US: ESPN",
    "US: ESPN 2",
    "MNF_ESPN",
    "MNF_MANNINGCAST",
    "MNF_POST_ESPN",
    "MNF_COUNTDOWN",
    "FOX_NEWS",
    "FOX_NEWS_US",
    "FOX NEWS",
    "US: FOX NEWS",
    "CNN",
    "CNN_US",
    "US: CNN",
    "TNT",
    "TNT_US",
    "US: TNT",
)

# Trap groups — cataloged for awareness, never the national-linear open.
TRAP_GROUPS = frozenset(
    {
        "ESPN+ SECTION",
        "ESPN UNLIMITED",
        "MAX SPORTS",
        "MAX SPORTS UK",
        "AMAZON SPORTS",
        "PLUTO U.S.A.",
        "TUBI TV",
        "TSN+ SPORTS",
        "SPORTSNET+",
        "FLO SPORTS",
        "NCAA CHANNELS",
    }
)

# Extra aliases beyond route_id / child title (schedule labels, shorthand).
EXTRA_ALIASES: dict[str, str] = {
    "ESPN": "ESPN_US",
    "ESPN2": "ESPN2_US",
    "ESPN 2": "ESPN2_US",
    "FOX_NEWS": "FOX_NEWS_US",
    "FOX NEWS": "FOX_NEWS_US",
    "CNN": "CNN_US",
    "TNT": "TNT_US",
    "MNF_ESPN": "ESPN_US",
    "MNF_POST_ESPN": "ESPN_US",
    "MNF_COUNTDOWN": "ESPN_US",
    "MNF_MANNINGCAST": "ESPN2_US",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db_path(root: Path | None = None) -> Path:
    from .guide_catalog import db_path as guide_db_path

    return guide_db_path(root)


def connect_db(root: Path | None = None) -> sqlite3.Connection:
    """Same SQLite as guide_catalog; ensure identity tables exist."""
    from .guide_catalog import connect_db as guide_connect

    con = guide_connect(root)
    ensure_schema(con)
    return con


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS parents (
            group_name TEXT PRIMARY KEY,
            demoted INTEGER DEFAULT 0,
            recordable INTEGER DEFAULT 1,
            kind TEXT,
            notes TEXT,
            updated_utc TEXT
        );

        CREATE TABLE IF NOT EXISTS open_targets (
            target_id TEXT PRIMARY KEY,
            parent TEXT NOT NULL,
            child_title TEXT NOT NULL,
            route_id TEXT,
            open_method TEXT NOT NULL,
            ban_search INTEGER DEFAULT 1,
            ban_groups TEXT,
            recordable INTEGER DEFAULT 1,
            guide_number INTEGER,
            notes TEXT,
            updated_utc TEXT
        );

        CREATE TABLE IF NOT EXISTS open_aliases (
            alias TEXT PRIMARY KEY,
            target_id TEXT NOT NULL,
            why TEXT,
            updated_utc TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_open_aliases_target ON open_aliases(target_id);
        CREATE INDEX IF NOT EXISTS idx_open_targets_parent ON open_targets(parent);
        CREATE INDEX IF NOT EXISTS idx_open_targets_child ON open_targets(child_title);
        """
    )
    # Stamp guide channel rows when columns exist (migration-safe).
    cols = {r[1] for r in con.execute("PRAGMA table_info(channels)").fetchall()}
    for col, decl in (
        ("route_id", "TEXT"),
        ("open_method", "TEXT"),
        ("ban_search", "INTEGER DEFAULT 0"),
        ("recordable", "INTEGER DEFAULT 1"),
        ("target_id", "TEXT"),
    ):
        if col not in cols:
            con.execute(f"ALTER TABLE channels ADD COLUMN {col} {decl}")
    con.commit()


def _norm_alias(token: str | None) -> str:
    raw = (token or "").strip().upper()
    raw = re.sub(r"\s+", " ", raw)
    return raw


def _kind_for_parent(group: str) -> str:
    g = group.upper()
    if "NEWS" in g:
        return "news"
    if "SPORT" in g or g.startswith("NFL") or "ESPN" in g or "NCAA" in g or "NBA" in g or "NHL" in g:
        return "sports"
    if "ENTERTAIN" in g or "MOVIE" in g:
        return "entertainment"
    if g.endswith("SECTION") or "/MY/" in g or g.startswith("US ABC") or g.startswith("US CBS"):
        return "local"
    if g in TRAP_GROUPS or "PLUTO" in g or "TUBI" in g:
        return "trap"
    return "other"


def sync_open_identity(root: Path | None = None) -> dict[str, Any]:
    """Rebuild parents + open_targets + aliases from tv_groups, routes, guide rows."""
    root = ensure_data_layout(root)
    from .guide_catalog import DEMOTE_GROUPS, load_groups
    from .streamers_nav import load_routes

    groups = load_groups(root)
    routes_doc = load_routes(root)
    routes = dict(routes_doc.get("routes") or {})
    now = _now()

    con = connect_db(root)
    try:
        # Parents from playlist groups.
        for g in groups:
            demoted = 1 if g in DEMOTE_GROUPS or g in TRAP_GROUPS else 0
            recordable = 0 if demoted else 1
            # Event packs are cataloged but not national-linear record targets.
            kind = _kind_for_parent(g)
            if kind == "trap":
                demoted = 1
                recordable = 0
            con.execute(
                """
                INSERT INTO parents(group_name, demoted, recordable, kind, notes, updated_utc)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(group_name) DO UPDATE SET
                    demoted=excluded.demoted,
                    recordable=excluded.recordable,
                    kind=excluded.kind,
                    notes=excluded.notes,
                    updated_utc=excluded.updated_utc
                """,
                (
                    g,
                    demoted,
                    recordable,
                    kind,
                    "from streamers_tv_groups.json",
                    now,
                ),
            )

        # Ensure route parents exist even if missing from groups file.
        for route in routes.values():
            parent = str(route.get("parent") or "").strip()
            if not parent:
                continue
            con.execute(
                """
                INSERT INTO parents(group_name, demoted, recordable, kind, notes, updated_utc)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(group_name) DO UPDATE SET updated_utc=excluded.updated_utc
                """,
                (
                    parent,
                    1 if parent in TRAP_GROUPS else 0,
                    0 if parent in TRAP_GROUPS else 1,
                    _kind_for_parent(parent),
                    "from nav route parent",
                    now,
                ),
            )

        # Open targets from taught nav routes (skip explicit BAD traps).
        targets_written = 0
        for rid, route in routes.items():
            rid_s = str(rid)
            if "BAD" in rid_s.upper() or str(route.get("goal") or "").endswith("_trap"):
                continue
            parent = str(route.get("parent") or "").strip()
            child = str(route.get("child") or "").strip()
            if not parent or not child:
                continue
            ban_groups = list(route.get("reject_groups") or []) + sorted(TRAP_GROUPS)
            # Unique preserve order
            seen: set[str] = set()
            ban_clean = []
            for b in ban_groups:
                if b not in seen:
                    seen.add(b)
                    ban_clean.append(b)
            guide_number = None
            row = con.execute(
                """
                SELECT number FROM channels
                WHERE UPPER(title)=? AND UPPER(COALESCE(group_name,''))=?
                LIMIT 1
                """,
                (child.upper(), parent.upper()),
            ).fetchone()
            if row:
                guide_number = int(row[0])
            else:
                # Title match only if under non-trap group.
                row = con.execute(
                    """
                    SELECT number, group_name FROM channels
                    WHERE UPPER(title)=?
                    ORDER BY demoted ASC, number ASC
                    LIMIT 5
                    """,
                    (child.upper(),),
                ).fetchone()
                if row and str(row[1] or "") not in TRAP_GROUPS:
                    # Prefer exact parent; otherwise accept if group matches parent.
                    if _norm_alias(str(row[1] or "")) == _norm_alias(parent):
                        guide_number = int(row[0])

            notes = str(route.get("why") or "")
            con.execute(
                """
                INSERT INTO open_targets(
                    target_id, parent, child_title, route_id, open_method,
                    ban_search, ban_groups, recordable, guide_number, notes, updated_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(target_id) DO UPDATE SET
                    parent=excluded.parent,
                    child_title=excluded.child_title,
                    route_id=excluded.route_id,
                    open_method=excluded.open_method,
                    ban_search=excluded.ban_search,
                    ban_groups=excluded.ban_groups,
                    recordable=excluded.recordable,
                    guide_number=COALESCE(excluded.guide_number, open_targets.guide_number),
                    notes=excluded.notes,
                    updated_utc=excluded.updated_utc
                """,
                (
                    rid_s,
                    parent,
                    child,
                    rid_s,
                    "section_route",
                    1,
                    json.dumps(ban_clean),
                    1,
                    guide_number,
                    notes,
                    now,
                ),
            )
            targets_written += 1

            # Stamp matching guide channel rows.
            if guide_number is not None:
                con.execute(
                    """
                    UPDATE channels SET
                        route_id=?, open_method='section_route', ban_search=1,
                        recordable=1, target_id=?
                    WHERE number=?
                    """,
                    (rid_s, rid_s, guide_number),
                )

            # Aliases: route id + child title + extras pointing here.
            alias_pairs = [
                (rid_s, "route_id"),
                (child, "child_title"),
                (_norm_alias(child).replace("US: ", "US:"), "child_norm"),
            ]
            for alias, why in alias_pairs:
                a = _norm_alias(alias)
                if not a:
                    continue
                con.execute(
                    """
                    INSERT INTO open_aliases(alias, target_id, why, updated_utc)
                    VALUES (?,?,?,?)
                    ON CONFLICT(alias) DO UPDATE SET
                        target_id=excluded.target_id,
                        why=excluded.why,
                        updated_utc=excluded.updated_utc
                    """,
                    (a, rid_s, why, now),
                )

        for alias, target_id in EXTRA_ALIASES.items():
            if target_id not in routes and not con.execute(
                "SELECT 1 FROM open_targets WHERE target_id=?", (target_id,)
            ).fetchone():
                continue
            con.execute(
                """
                INSERT INTO open_aliases(alias, target_id, why, updated_utc)
                VALUES (?,?,?,?)
                ON CONFLICT(alias) DO UPDATE SET
                    target_id=excluded.target_id,
                    why=excluded.why,
                    updated_utc=excluded.updated_utc
                """,
                (_norm_alias(alias), target_id, "extra_alias", now),
            )

        # Shortcuts with section_route — keep aliases in sync.
        try:
            from .streamers_open import load_shortcuts

            for sid, row in (load_shortcuts(root).get("shortcuts") or {}).items():
                open_meta = row.get("open") if isinstance(row, dict) else None
                if not isinstance(open_meta, dict):
                    continue
                if open_meta.get("method") != "section_route":
                    continue
                rid = str(open_meta.get("route_id") or "").strip()
                if not rid:
                    continue
                if not con.execute(
                    "SELECT 1 FROM open_targets WHERE target_id=?", (rid,)
                ).fetchone():
                    continue
                con.execute(
                    """
                    INSERT INTO open_aliases(alias, target_id, why, updated_utc)
                    VALUES (?,?,?,?)
                    ON CONFLICT(alias) DO UPDATE SET
                        target_id=excluded.target_id,
                        why=excluded.why,
                        updated_utc=excluded.updated_utc
                    """,
                    (_norm_alias(sid), rid, "shortcut_id", now),
                )
        except Exception:
            pass

        # Mark trap-group guide rows as not the open path.
        con.execute(
            f"""
            UPDATE channels SET ban_search=1, recordable=0, open_method=COALESCE(open_method, 'trap_group')
            WHERE group_name IN ({",".join("?" for _ in TRAP_GROUPS)})
            """,
            tuple(TRAP_GROUPS),
        )

        con.commit()
        parent_n = con.execute("SELECT COUNT(*) FROM parents").fetchone()[0]
        target_n = con.execute("SELECT COUNT(*) FROM open_targets").fetchone()[0]
        alias_n = con.execute("SELECT COUNT(*) FROM open_aliases").fetchone()[0]
        missing_guide = [
            dict(r)
            for r in con.execute(
                """
                SELECT target_id, parent, child_title, route_id
                FROM open_targets WHERE guide_number IS NULL
                ORDER BY target_id
                """
            ).fetchall()
        ]
        return {
            "ok": True,
            "parents": parent_n,
            "targets": target_n,
            "aliases": alias_n,
            "targets_written": targets_written,
            "missing_guide_numbers": missing_guide,
            "db": str(db_path(root)),
            "updated_utc": now,
        }
    finally:
        con.close()


def resolve_open_identity(
    token: str | None,
    *,
    root: Path | None = None,
    sync_if_empty: bool = True,
) -> dict[str, Any] | None:
    """Resolve any channel/shortcut/title token to the one correct open path.

    Returns None when the token is not a controlled linear (caller may search
    for event cards). When ban_search is set, callers must not search.
    """
    alias = _norm_alias(token)
    if not alias:
        return None

    con = connect_db(root)
    try:
        if sync_if_empty:
            n = con.execute("SELECT COUNT(*) FROM open_targets").fetchone()[0]
            if not n:
                con.close()
                sync_open_identity(root)
                con = connect_db(root)

        row = con.execute(
            """
            SELECT a.alias, t.*
            FROM open_aliases a
            JOIN open_targets t ON t.target_id = a.target_id
            WHERE a.alias=?
            """,
            (alias,),
        ).fetchone()
        if not row:
            # Soft: strip punctuation / US: prefix variants already normalized.
            return None
        ban_groups = []
        try:
            ban_groups = json.loads(row["ban_groups"] or "[]")
        except Exception:
            ban_groups = []
        return {
            "ok": True,
            "alias": row["alias"],
            "target_id": row["target_id"],
            "shortcut_id": row["target_id"],
            "parent": row["parent"],
            "child": row["child_title"],
            "child_title": row["child_title"],
            "route_id": row["route_id"] or row["target_id"],
            "nav_route": row["route_id"] or row["target_id"],
            "open_via": "nav",
            "open_method": row["open_method"],
            "ban_search": bool(row["ban_search"]),
            "ban_groups": ban_groups,
            "recordable": bool(row["recordable"]),
            "guide_number": row["guide_number"],
            "notes": row["notes"],
        }
    finally:
        con.close()


def apply_identity_to_job(job: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Stamp nav_route / open_via on a job dict from the identity DB."""
    out = dict(job or {})
    token = (
        out.get("nav_route")
        or out.get("shortcut_id")
        or out.get("channel_id")
        or (out.get("guide") or {}).get("channel_title")
    )
    ident = resolve_open_identity(str(token) if token else None, root=root)
    if not ident:
        return out
    out["nav_route"] = ident["nav_route"]
    out["open_via"] = "nav"
    out.setdefault("shortcut_id", ident["shortcut_id"])
    out["open_identity"] = {
        "parent": ident["parent"],
        "child": ident["child"],
        "route_id": ident["route_id"],
        "ban_search": ident["ban_search"],
        "guide_number": ident["guide_number"],
    }
    return out


def search_forbidden(token: str | None, *, root: Path | None = None) -> bool:
    """True when this token must open via nav only (never search / ESPN+)."""
    ident = resolve_open_identity(token, root=root)
    if ident and ident.get("ban_search"):
        return True
    a = _norm_alias(token)
    if a in {_norm_alias(x) for x in BAN_SEARCH_ALIASES}:
        return True
    if a.startswith("ESPN") and a not in {"ESPN_MAX", "ESPN_MAX_BAD"}:
        return True
    return False
