"""Full Streamers guide catalog — channel number + title + group database.

Deep-dives the All-channels rail group-by-group, records every numbered row,
and keeps a SQLite DB + daily JSONL so scheduling can target exact channels
(Atlanta WSB = number N, not a Pluto near-miss).

Daily: ``python -m tools.windows_lab guide-catalog daily``
Lookup: ``python -m tools.windows_lab guide-catalog lookup --calls WSB``
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .instances import adb, connect_adb, get_instance, launch_bluestacks, wait_for_adb
from .streamers_open import DEFAULT_INSTANCE, _dump_ui, _tap_text, _texts

# Booth / national first — full playlist (~20k) continues after these.
PRIORITY_GROUPS = (
    "US ABC SECTION",
    "US CBS SECTION",
    "US NBC SECTION",
    "US FOX SECTION",
    "US SPORTS",
    "US NEWS",
    "US ENTERTAINMENT",
    "NFL A",
    "NFL TEAMS/CHANNELS",
    "NFL Y",
    "NFL T",
    "ROKU TV",
    "US CW/MY/PBS SECTION",
    "ESPN+ SECTION",
    "ESPN UNLIMITED",
    "NBA SECTION",
    "NHL SECTION",
    "NCAA CHANNELS",
)

# Still cataloged, but never preferred for booth/national ads.
DEMOTE_GROUPS = frozenset(
    {
        "PLUTO U.S.A.",
        "TUBI TV",
        "MAX SPORTS",
        "MAX SPORTS UK",
        "AMAZON SPORTS",
        "TSN+ SPORTS",
        "SPORTSNET+",
        "FLO SPORTS",
        "FLO HOCKEY",
        "FLO COLLEGE",
        "ESPN+ SECTION",
        "ESPN UNLIMITED",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def catalog_dir(root: Path | None = None) -> Path:
    d = ensure_data_layout(root) / "indexes" / "guide_catalog"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "guide_catalog.sqlite"


def groups_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "streamers_tv_groups.json"


def board_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "GUIDE_CATALOG.md"


def scan_state_path(root: Path | None = None) -> Path:
    return catalog_dir(root) / "scan_state.json"


def connect_db(root: Path | None = None) -> sqlite3.Connection:
    path = db_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS channels (
            number INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            group_name TEXT,
            kind TEXT,
            network TEXT,
            calls TEXT,
            state TEXT,
            city TEXT,
            market TEXT,
            demoted INTEGER DEFAULT 0,
            first_seen_utc TEXT,
            last_seen_utc TEXT,
            last_scan_id TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_channels_group ON channels(group_name);
        CREATE INDEX IF NOT EXISTS idx_channels_calls ON channels(calls);
        CREATE INDEX IF NOT EXISTS idx_channels_network ON channels(network);
        CREATE INDEX IF NOT EXISTS idx_channels_title ON channels(title);

        CREATE TABLE IF NOT EXISTS scans (
            scan_id TEXT PRIMARY KEY,
            started_utc TEXT,
            finished_utc TEXT,
            instance_id TEXT,
            mode TEXT,
            channel_count INTEGER,
            groups_done TEXT,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS scan_rows (
            scan_id TEXT,
            number INTEGER,
            title TEXT,
            group_name TEXT,
            kind TEXT,
            PRIMARY KEY (scan_id, number)
        );
        """
    )
    # Parent→child open identity lives in the same DB (one correct path per linear).
    try:
        from .open_identity import ensure_schema

        ensure_schema(con)
    except Exception:
        pass
    return con


def load_groups(root: Path | None = None) -> list[str]:
    path = groups_path(root)
    if not path.is_file():
        return list(PRIORITY_GROUPS)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        groups = [str(g) for g in (data.get("groups") or []) if str(g).strip()]
        return groups or list(PRIORITY_GROUPS)
    except Exception:
        return list(PRIORITY_GROUPS)


PARENT_REFRESH_HOURS = 24


def groups_age_hours(root: Path | None = None, *, now: datetime | None = None) -> float | None:
    """Hours since streamers_tv_groups.json was collected. None if unknown."""
    path = groups_path(root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = str(data.get("collected_utc") or "")
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except (OSError, ValueError, TypeError):
        return None
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    return (clock.astimezone(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600.0


def groups_stale(
    root: Path | None = None,
    *,
    max_age_h: float = PARENT_REFRESH_HOURS,
    now: datetime | None = None,
) -> bool:
    age = groups_age_hours(root, now=now)
    return age is None or age >= float(max_age_h)


def _bounds(raw: str) -> tuple[int, int, int, int] | None:
    m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", raw or "")
    if not m:
        return None
    return tuple(map(int, m.groups()))  # type: ignore[return-value]


def parse_guide_grid(ui: ET.Element) -> tuple[str, list[dict[str, Any]]]:
    """Parse channel number gutter + title column from a guide dump."""
    texts: list[tuple[str, tuple[int, int, int, int]]] = []
    for node in ui.iter("node"):
        text = (node.attrib.get("text") or "").strip()
        box = _bounds(node.attrib.get("bounds") or "")
        if not text or not box or text == "No information":
            continue
        texts.append((text, box))

    section = ""
    for text, box in texts:
        x1, y1, x2, y2 = box
        if y1 < 140 and x1 > 900 and "AM" not in text and "PM" not in text:
            # Prefer SECTION / pack headers over program blurbs.
            if (
                text.endswith("SECTION")
                or text.endswith("CHANNELS")
                or text.endswith("SPORTS")
                or text.startswith("US ")
                or "PLUTO" in text.upper()
                or "TUBI" in text.upper()
                or "NFL" in text.upper()
                or "ROKU" in text.upper()
            ):
                section = text
                break
            if not section and len(text) < 40:
                section = text

    numbers = [
        (text, box)
        for text, box in texts
        if text.isdigit() and box[0] < 120 and box[1] > 350
    ]
    rows: list[dict[str, Any]] = []
    for number, box in numbers:
        mid = (box[1] + box[3]) / 2
        name = ""
        for text, other in texts:
            if text == number:
                continue
            if other[0] < 140 or other[0] > 520:
                continue
            if other[1] - 8 <= mid <= other[3] + 8:
                name = text
                break
        if not name:
            continue
        kind = "section" if name.startswith("-------") or set(name) <= set("- ") else "channel"
        rows.append(
            {
                "number": int(number),
                "title": name,
                "group_name": section,
                "kind": kind,
            }
        )
    return section, rows


def enrich_row(row: dict[str, Any]) -> dict[str, Any]:
    """Attach network/calls/city when title looks like a US local."""
    from .us_locals import parse_local_title

    out = dict(row)
    parsed = parse_local_title(str(out.get("title") or ""))
    if parsed:
        out["network"] = parsed.get("network")
        out["calls"] = parsed.get("calls")
        out["state"] = parsed.get("state") or None
        out["city"] = parsed.get("city") or None
        out["market"] = parsed.get("city") or None
    group = str(out.get("group_name") or "")
    out["demoted"] = 1 if group in DEMOTE_GROUPS else 0
    return out


def upsert_channels(
    rows: list[dict[str, Any]],
    *,
    scan_id: str,
    root: Path | None = None,
    jsonl: Path | None = None,
) -> int:
    """Upsert enriched rows into SQLite (+ optional daily JSONL). Returns new/changed count."""
    if not rows:
        return 0
    con = connect_db(root)
    now = _now_iso()
    changed = 0
    try:
        for raw in rows:
            if raw.get("kind") == "section":
                continue
            row = enrich_row(raw)
            num = int(row["number"])
            title = str(row["title"])
            group = str(row.get("group_name") or "") or None
            cur = con.execute("SELECT title, group_name FROM channels WHERE number=?", (num,))
            prev = cur.fetchone()
            if prev is None:
                con.execute(
                    """
                    INSERT INTO channels(
                        number, title, group_name, kind, network, calls, state, city, market,
                        demoted, first_seen_utc, last_seen_utc, last_scan_id
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        num,
                        title,
                        group,
                        row.get("kind") or "channel",
                        row.get("network"),
                        row.get("calls"),
                        row.get("state"),
                        row.get("city"),
                        row.get("market"),
                        int(row.get("demoted") or 0),
                        now,
                        now,
                        scan_id,
                    ),
                )
                changed += 1
            else:
                con.execute(
                    """
                    UPDATE channels SET
                        title=?, group_name=COALESCE(?, group_name), kind=?,
                        network=COALESCE(?, network), calls=COALESCE(?, calls),
                        state=COALESCE(?, state), city=COALESCE(?, city),
                        market=COALESCE(?, market), demoted=?,
                        last_seen_utc=?, last_scan_id=?
                    WHERE number=?
                    """,
                    (
                        title,
                        group,
                        row.get("kind") or "channel",
                        row.get("network"),
                        row.get("calls"),
                        row.get("state"),
                        row.get("city"),
                        row.get("market"),
                        int(row.get("demoted") or 0),
                        now,
                        scan_id,
                        num,
                    ),
                )
                if prev["title"] != title or (prev["group_name"] or "") != (group or ""):
                    changed += 1
            con.execute(
                """
                INSERT OR REPLACE INTO scan_rows(scan_id, number, title, group_name, kind)
                VALUES (?,?,?,?,?)
                """,
                (scan_id, num, title, group, row.get("kind") or "channel"),
            )
            if jsonl is not None:
                with jsonl.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "scan_utc": now,
                                "scan_id": scan_id,
                                "number": num,
                                "title": title,
                                "group": group,
                                "kind": row.get("kind"),
                                "network": row.get("network"),
                                "calls": row.get("calls"),
                                "demoted": bool(row.get("demoted")),
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
        con.commit()
    finally:
        con.close()
    return changed


def import_legacy(root: Path | None = None) -> dict[str, Any]:
    """Seed DB from Nov-10 partial NCAA JSON if present."""
    root = ensure_data_layout(root)
    legacy = root / "indexes" / "streamers_guide_channels.json"
    if not legacy.is_file():
        return {"ok": False, "error": "no_legacy"}
    data = json.loads(legacy.read_text(encoding="utf-8"))
    scan_id = f"legacy_{str(data.get('collected_utc') or 'import')[:10]}"
    rows = [
        {
            "number": int(c["number"]),
            "title": c.get("name") or c.get("title"),
            "group_name": c.get("section_on_screen") or c.get("group"),
            "kind": c.get("kind") or "channel",
        }
        for c in (data.get("channels") or [])
        if c.get("number") is not None
    ]
    n = upsert_channels(rows, scan_id=scan_id, root=root)
    con = connect_db(root)
    try:
        total = con.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        con.execute(
            """
            INSERT OR REPLACE INTO scans(scan_id, started_utc, finished_utc, instance_id, mode, channel_count, notes)
            VALUES (?,?,?,?,?,?,?)
            """,
            (scan_id, data.get("collected_utc"), _now_iso(), None, "legacy_import", total, str(legacy)),
        )
        con.commit()
    finally:
        con.close()
    return {"ok": True, "imported": len(rows), "changed": n, "total": total, "scan_id": scan_id}


def _ui_is_epg_grid(texts: list[str]) -> bool:
    """True when Streamers shows the channel EPG (not the left SECTION rail).

    National rows: ``US: ESPN``. DMA rows: ``WI | Milwaukee | FOX WITI``.
    Group headers (``US SPORTS``, ``US FOX SECTION``) also appear *inside* the
    EPG — they are not proof of the left genre rail.
    """
    us_rows = sum(1 for t in texts if t.startswith("US:"))
    dma_rows = sum(1 for t in texts if " | " in t and len(t) < 90)
    numbered = sum(1 for t in texts if t.isdigit() and 1 <= int(t) <= 99999)
    joined = " ".join(texts)
    has_clock = ("AM" in joined) or ("PM" in joined)
    liveish = any("ᴸᶦᵛᵉ" in t or "LIVE" in t.upper() or "ᴺᵉʷ" in t for t in texts)
    if us_rows >= 2 and has_clock:
        return True
    if dma_rows >= 2 and has_clock:
        return True
    if numbered >= 3 and has_clock and (us_rows >= 1 or dma_rows >= 1):
        return True
    if (us_rows >= 1 or dma_rows >= 1) and has_clock and liveish:
        return True
    return False


def _rail_parent_labels(texts: list[str]) -> list[str]:
    return [
        t
        for t in texts
        if t.endswith("SECTION")
        or t
        in {
            "US SPORTS",
            "US NEWS",
            "US ENTERTAINMENT",
            "US MOVIES",
            "US KIDS",
            "NBA SECTION",
            "NHL SECTION",
            "NFL A",
            "NFL Y",
            "NFL T",
            "ROKU TV",
            "All channels",
            "Favorites",
        }
    ]


def _section_rail_chrome(texts: list[str]) -> bool:
    """True when the left genre/SECTION list is usable (not a channel EPG).

    A lone ``* SECTION`` / ``US SPORTS`` string is also the EPG header. All /
    Favorites, or several distinct parents, means the genre list is on-screen
    (even if a schedule peek shares the dump).
    """
    if "All channels" in texts or "Favorites" in texts:
        return True
    parents = _rail_parent_labels(texts)
    # Many parents = left genre list (dump may still include a peek schedule).
    if len(set(parents)) >= 3:
        return True
    if _ui_is_epg_grid(texts):
        return False
    numbered = sum(1 for t in texts if t.isdigit() and 1 <= int(t) <= 99999)
    return len(set(parents)) >= 2 and numbered < 2


def _retreat_to_section_rail(instance: dict[str, Any], probe: Path) -> dict[str, Any]:
    """Short Back out of a channel EPG until All channels / SECTION labels show.

    Left-rail swipes on an EPG only scroll channel rows — that was the stuck
    catalog bug. Short Back (not long-press) returns the genre list.
    """
    steps: list[str] = []
    try:
        probe.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    ui = _dump_ui(instance, probe / "retreat0.xml")
    texts = _texts(ui)
    if _section_rail_chrome(texts):
        return {"ok": True, "via": "already_rail", "ui": ui, "texts": texts, "steps": steps}
    for i in range(5):
        adb(instance, ["shell", "input", "keyevent", "4"])
        time.sleep(0.75)
        steps.append(f"back_{i}")
        ui = _dump_ui(instance, probe / f"retreat_{i}.xml")
        texts = _texts(ui)
        # Too many Backs → BlueStacks home; relaunch Streamers once.
        if any("popular games" in t.lower() or "search for games" in t.lower() for t in texts):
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
            time.sleep(3.0)
            steps.append("relaunch_streamers")
            ui = _dump_ui(instance, probe / "retreat_relaunch.xml")
            texts = _texts(ui)
        if _section_rail_chrome(texts):
            return {"ok": True, "via": "+".join(steps), "ui": ui, "texts": texts, "steps": steps}
        if "TV guide" in texts:
            _tap_text(instance, ui, "TV guide")
            time.sleep(1.4)
            steps.append("tv_guide")
            ui = _dump_ui(instance, probe / "retreat_tvguide.xml")
            texts = _texts(ui)
            if _section_rail_chrome(texts):
                return {"ok": True, "via": "+".join(steps), "ui": ui, "texts": texts, "steps": steps}
    return {
        "ok": False,
        "via": "+".join(steps) or "none",
        "ui": ui,
        "texts": texts,
        "steps": steps,
        "error": "could_not_reach_section_rail",
    }


def _ensure_all_channels(instance: dict[str, Any], probe: Path) -> ET.Element:
    ui = _dump_ui(instance, probe / "catalog_home.xml")
    texts = _texts(ui)
    if _ui_is_epg_grid(texts) or not _section_rail_chrome(texts):
        retreated = _retreat_to_section_rail(instance, probe / "ensure_retreat")
        ui = retreated.get("ui") or ui
        texts = list(retreated.get("texts") or _texts(ui))
    if "All channels" in texts:
        _tap_text(instance, ui, "All channels")
        time.sleep(1.0)
        ui = _dump_ui(instance, probe / "catalog_all.xml")
    elif "Favorites" in texts:
        # Favorites hides most groups — try All channels after peek.
        adb(instance, ["shell", "input", "tap", "40", "200"])
        time.sleep(0.6)
        ui = _dump_ui(instance, probe / "catalog_peek.xml")
        if "All channels" in _texts(ui):
            _tap_text(instance, ui, "All channels")
            time.sleep(1.0)
            ui = _dump_ui(instance, probe / "catalog_all.xml")
    return ui


def _exit_guide_to_player(instance: dict[str, Any]) -> dict[str, Any]:
    """Leave the channel guide so scan does not abandon Streamers on EPG chrome.

    On this BlueStacks build ``keyevent --longpress BACK`` often no-ops while the
    EPG is up. What works: triple-tap the highlighted live program cell (center
    of the schedule row), which opens player chrome.
    """
    steps: list[str] = []
    probe = Path(
        str(
            (instance.get("work_dir") or "")
            or (ensure_data_layout() / "work" / "guide_catalog" / "exit_guide")
        )
    )
    try:
        probe.mkdir(parents=True, exist_ok=True)
    except Exception:
        probe = ensure_data_layout() / "work" / "guide_catalog" / "exit_guide"
        probe.mkdir(parents=True, exist_ok=True)

    def _kind() -> str:
        try:
            from .streamers_recover import snapshot

            iid = str(instance.get("id") or DEFAULT_INSTANCE)
            return str(snapshot(iid, take_frame=False).get("kind") or "")
        except Exception:
            return ""

    kind0 = _kind()
    if kind0 and kind0 not in {"guide", "guide_like", "empty_event_guide"}:
        return {
            "ok": True,
            "action": "exit_guide_to_player",
            "via": "already_off_guide",
            "kind": kind0,
            "steps": [f"kind:{kind0}"],
        }

    # Shared path: focused Live cell triple-tap + upper-center lock (see rematchimize_player).
    try:
        from .streamers_recover import rematchimize_player

        rem = rematchimize_player(instance)
        steps.extend(list(rem.get("steps") or [])[:8])
        steps.append(f"rematchimize:{rem.get('action')}")
        time.sleep(0.8)
    except Exception as exc:  # noqa: BLE001
        steps.append(f"rematchimize_err:{exc}")

    kind = _kind()
    if kind and kind not in {"guide", "guide_like", "empty_event_guide"}:
        # Confirm it stays off the guide (triple-tap used to bounce via TV-guide tile).
        time.sleep(1.0)
        kind2 = _kind()
        if kind2 and kind2 not in {"guide", "guide_like", "empty_event_guide"}:
            return {
                "ok": True,
                "action": "exit_guide_to_player",
                "via": "rematchimize_stable",
                "kind": kind2,
                "steps": steps,
            }
        steps.append(f"bounced_to:{kind2}")
        kind = kind2

    # Last resort when preview is black / rematchimize no-ops: full picture recover
    # (opens a live fallback like ESPN) instead of abandoning the booth on EPG.
    try:
        from .streamers_recover import ensure_picture

        iid = str(instance.get("id") or DEFAULT_INSTANCE)
        pic = ensure_picture(iid)
        steps.append(f"ensure_picture:{pic.get('final_kind') or pic.get('ok')}")
        kind = str(pic.get("final_kind") or _kind() or "")
        if kind and kind not in {"guide", "guide_like", "empty_event_guide"}:
            return {
                "ok": True,
                "action": "exit_guide_to_player",
                "via": "ensure_picture",
                "kind": kind,
                "steps": steps,
                "picture": {k: pic.get(k) for k in ("ok", "final_kind", "steps")},
            }
    except Exception as exc:  # noqa: BLE001
        steps.append(f"ensure_picture_err:{exc}")

    kind = _kind()
    return {
        "ok": bool(kind and kind not in {"guide", "guide_like", "empty_event_guide"}),
        "action": "exit_guide_to_player",
        "via": "failed",
        "kind": kind or "unknown",
        "steps": steps,
    }


def _open_group_via_nav(
    instance: dict[str, Any],
    group: str,
    *,
    root: Path,
    probe: Path,
) -> dict[str, Any]:
    """Open a parent SECTION using streamers_nav atoms (confirmed for US NEWS)."""
    import uuid
    from datetime import datetime, timezone

    try:
        from .streamers_nav import observe, run_atom
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"nav_import:{exc}"}

    traj = (
        "census_"
        + datetime.now(timezone.utc).strftime("%H%M%S")
        + "_"
        + uuid.uuid4().hex[:5]
    )
    state: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    obs = observe(instance, root=root, traj_id=traj, step=0, tag="census_start")
    for i, atom in enumerate(
        [
            {"op": "ensure_guide", "need_us_sports": False},
            {"op": "tap_all_channels"},
            {"op": "open_section", "section": group, "optional": False},
        ],
        start=1,
    ):
        obs = observe(instance, root=root, traj_id=traj, step=i, tag=f"pre_{atom['op']}")
        result = run_atom(
            str(atom["op"]),
            instance,
            obs,
            atom,
            root=root,
            traj_id=traj,
            step=i,
            state=state,
        )
        time.sleep(0.35)
        after = observe(instance, root=root, traj_id=traj, step=i, tag=f"post_{atom['op']}")
        steps.append(
            {
                "op": atom["op"],
                "ok": bool(result.get("ok")),
                "place": after.get("place"),
                "error": result.get("error"),
            }
        )
        # tap_all_channels may soft-fail when already on All — keep going.
        if not result.get("ok") and atom["op"] == "open_section":
            return {
                "ok": False,
                "error": result.get("error") or "open_section_failed",
                "via": "nav",
                "steps": steps,
                "traj_id": traj,
            }
        obs = after
    return {"ok": True, "via": "nav_open_section", "steps": steps, "traj_id": traj}


def _open_group(instance: dict[str, Any], group: str, probe: Path) -> dict[str, Any]:
    ui = _ensure_all_channels(instance, probe)
    texts = _texts(ui)
    if group in texts:
        _tap_text(instance, ui, group)
        time.sleep(1.1)
        return {"ok": True, "via": "visible"}
    if not _section_rail_chrome(texts):
        # EPG left-swipes only scroll channels — retreat to SECTION rail first.
        retreated = _retreat_to_section_rail(instance, probe / "open_retreat")
        ui = retreated.get("ui") or ui
        texts = list(retreated.get("texts") or _texts(ui))
        if group in texts:
            _tap_text(instance, ui, group)
            time.sleep(1.1)
            return {"ok": True, "via": f"retreat:{retreated.get('via')}"}
        if not _section_rail_chrome(texts) and len(_rail_parent_labels(texts)) < 2:
            return {
                "ok": False,
                "error": f"epg_grid_not_section_rail:{group}",
                "seen": texts[:20],
                "retreat": {k: retreated.get(k) for k in ("ok", "via", "error", "steps")},
                "hint": "Still on channel EPG after Back — abort rail thrash",
            }
        # Re-tap All channels so the genre list is selected before scrolling.
        if "All channels" in texts:
            _tap_text(instance, ui, "All channels")
            time.sleep(0.9)
            ui = _dump_ui(instance, probe / "open_all_after_retreat.xml")
            texts = _texts(ui)
            if group in texts:
                _tap_text(instance, ui, group)
                time.sleep(1.1)
                return {"ok": True, "via": "retreat_all_visible"}
    # Scroll the *group* column (x≈300). x=180 hits the icon rail and barely
    # moves — that made NBA/NHL SECTION look "missing" while US FOX stayed put.
    last_sig = ""
    same = 0
    for i in range(28):
        adb(instance, ["shell", "input", "swipe", "300", "800", "300", "220", "500"])
        time.sleep(0.45)
        ui = _dump_ui(instance, probe / f"catalog_rail_{i}.xml")
        texts = _texts(ui)
        sig = "|".join(texts[:24])
        if sig == last_sig:
            same += 1
            if same >= 3:
                return {
                    "ok": False,
                    "error": f"rail_scroll_stuck:{group}",
                    "seen": texts[:20],
                    "at": i,
                }
        else:
            same = 0
            last_sig = sig
        # Pure EPG with no parent labels — abort. Schedule peek beside the rail is OK.
        if _ui_is_epg_grid(texts) and not _section_rail_chrome(texts) and len(_rail_parent_labels(texts)) < 2:
            return {
                "ok": False,
                "error": f"epg_grid_not_section_rail:{group}",
                "seen": texts[:20],
                "at": i,
            }
        if "All channels" in texts and i == 0:
            _tap_text(instance, ui, "All channels")
            time.sleep(0.8)
            ui = _dump_ui(instance, probe / "catalog_all2.xml")
            texts = _texts(ui)
        if group in texts:
            _tap_text(instance, ui, group)
            time.sleep(1.1)
            return {"ok": True, "via": f"rail_scroll_{i}"}
    # Also try dashed in-grid header (shorter — fail fast on unchanged pages).
    last_sig = ""
    same = 0
    for i in range(12):
        ui = _dump_ui(instance, probe / f"catalog_grid_{i}.xml")
        texts = _texts(ui)
        hit = next((t for t in texts if group.lower() in t.lower() and t.startswith("-------")), None)
        if hit or group in texts:
            _tap_text(instance, ui, hit or group)
            time.sleep(1.0)
            return {"ok": True, "via": f"grid_header_{i}"}
        sig = "|".join(texts[:24])
        if sig == last_sig:
            same += 1
            if same >= 3:
                break
        else:
            same = 0
            last_sig = sig
        adb(instance, ["shell", "input", "swipe", "900", "820", "900", "280", "480"])
        time.sleep(0.4)
    return {"ok": False, "error": f"group_not_found:{group}", "seen": texts[:20]}


def scan_linear(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    scan_id: str | None = None,
    max_swipes: int = 400,
    label: str = "ALL_CHANNELS",
) -> dict[str, Any]:
    """Scroll the All-channels number gutter end-to-end (most reliable full census).

    Does not depend on left-rail SECTION taps. Records chrome group labels when visible.
    """
    return scan_group(
        label,
        instance_id=instance_id,
        root=root,
        scan_id=scan_id,
        max_swipes=max_swipes,
        linear=True,
    )


def scan_group(
    group: str,
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    scan_id: str | None = None,
    max_swipes: int = 120,
    linear: bool = False,
) -> dict[str, Any]:
    """Walk one group grid (or linear All-channels) and upsert every numbered channel."""
    root = ensure_data_layout(root)
    scan_id = scan_id or f"scan_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
    instance = get_instance(instance_id, root)
    launch_bluestacks(instance, launch_app=True)
    connect_adb(instance)
    if not wait_for_adb(instance, seconds=60):
        return {"ok": False, "error": "ADB not ready", "group": group}

    # Soft rail/home heal only — full ensure_ready_for_open hangs mid-catalog
    # and blocks the parent census the orchestrator needs.
    try:
        from .streamers_alive import ensure_streamers_alive

        ensure_streamers_alive(instance_id, root=root, recover=True)
    except Exception:
        pass

    probe = root / "work" / "guide_catalog" / scan_id
    probe.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    jsonl = catalog_dir(root) / f"{day}.jsonl"

    if linear:
        _ensure_all_channels(instance, probe)
        # Jump toward low channel numbers (swipe down repeatedly).
        for _ in range(8):
            adb(instance, ["shell", "input", "swipe", "400", "400", "400", "820", "320"])
            time.sleep(0.35)
        opened = {"ok": True, "via": "linear_all_channels"}
    else:
        # Prefer streamers_nav open_section (knows US NEWS / Entertainment confirm).
        # Legacy _open_group often "succeeds" on the rail with 0 numbered rows.
        opened = _open_group_via_nav(instance, group, root=root, probe=probe)
        if not opened.get("ok"):
            opened = _open_group(instance, group, probe)
        if not opened.get("ok"):
            err = str(opened.get("error") or "")
            # Root cause: thrashing EPG pretending to be SECTION rail, then
            # "succeeding" linear_fallback with 0 channels for NBA/NHL.
            if "epg_grid_not_section_rail" in err or "rail_scroll_stuck" in err:
                leave = _exit_guide_to_player(instance)
                return {
                    "ok": False,
                    "group": group,
                    "scan_id": scan_id,
                    "error": err,
                    "channels": 0,
                    "open": opened,
                    "left_guide": leave,
                }
            # Other open failures: optional linear walk of whatever grid is up.
            _ensure_all_channels(instance, probe)
            opened = {"ok": True, "via": "linear_fallback", "section_error": opened.get("error")}
            linear = True

    by_number: dict[int, dict[str, Any]] = {}
    still = 0
    last_top = None
    passes = 0
    dump_fails = 0
    try:
        for i in range(max_swipes):
            ui = None
            for attempt in range(3):
                try:
                    ui = _dump_ui(instance, probe / f"g_{i:03d}.xml")
                    dump_fails = 0
                    break
                except Exception:
                    time.sleep(0.8 + attempt)
                    try:
                        from .ui_dump import heal_adb_for_dump

                        heal_adb_for_dump(instance, root=root, allow_recover_streamers=False)
                    except Exception:
                        try:
                            connect_adb(instance)
                        except Exception:
                            pass
            if ui is None:
                dump_fails += 1
                if dump_fails >= 4:
                    leave = _exit_guide_to_player(instance)
                    return {
                        "ok": False,
                        "group": group,
                        "scan_id": scan_id,
                        "error": "uiautomator_dump_failed",
                        "channels": len(by_number),
                        "passes": passes,
                        "left_guide": leave,
                    }
                adb(instance, ["shell", "input", "swipe", "400", "820", "400", "500", "280"])
                time.sleep(0.5)
                continue
            section, rows = parse_guide_grid(ui)
            # Only fill blank chrome; never overwrite a different section label.
            for r in rows:
                if not r.get("group_name"):
                    r["group_name"] = group
            added = 0
            for r in rows:
                n = int(r["number"])
                if n not in by_number:
                    by_number[n] = r
                    added += 1
                else:
                    by_number[n] = r
            if rows:
                upsert_channels(rows, scan_id=scan_id, root=root, jsonl=jsonl)
            top = rows[0]["number"] if rows else None
            passes += 1
            if added == 0 and top == last_top:
                still += 1
                if still >= 3:
                    break
            else:
                still = 0
            last_top = top
            adb(instance, ["shell", "input", "swipe", "400", "820", "400", "500", "280"])
            time.sleep(0.4)
    finally:
        # Never leave Streamers parked on the guide after a catalog pass.
        leave = _exit_guide_to_player(instance)

    return {
        "ok": True,
        "group": group,
        "scan_id": scan_id,
        "passes": passes,
        "channels": len(by_number),
        "open": opened,
        "sample": list(by_number.values())[:5],
        "left_guide": leave,
    }


def _ordered_groups(*, priority_only: bool, root: Path | None = None) -> list[str]:
    all_groups = load_groups(root)
    if priority_only:
        return list(PRIORITY_GROUPS)
    # Priority first, then remaining (demoted last).
    rest = [g for g in all_groups if g not in PRIORITY_GROUPS]
    demoted = [g for g in rest if g in DEMOTE_GROUPS]
    normal = [g for g in rest if g not in DEMOTE_GROUPS]
    seen: set[str] = set()
    out: list[str] = []
    for g in list(PRIORITY_GROUPS) + normal + demoted:
        if g not in seen:
            seen.add(g)
            out.append(g)
    return out


def _refuse_if_booth(root: Path | None = None) -> dict[str, Any] | None:
    """Catalog must never fight a booth-held capture (was thrashing FOX NEWS off air)."""
    try:
        from .capture_pause import is_paused

        st = is_paused(root)
        if st.get("active") and st.get("booth"):
            return {
                "ok": False,
                "error": "booth_held",
                "lesson": (
                    "Booth LOCKED — guide-catalog must not dump/swipe Streamers. "
                    f"why={st.get('why')}"
                ),
                "pause": st,
            }
    except Exception:
        pass
    return None


def _refuse_if_live_capture(
    instance_id: str,
    *,
    root: Path | None = None,
    caller: str = "guide_catalog",
) -> dict[str, Any] | None:
    """Never census/dump a box that is mid-capture (empty hierarchy → hang pages)."""
    try:
        from .fleet_clash import refuse_if_live_capture

        return refuse_if_live_capture(instance_id, root=root, caller=caller)
    except Exception:
        return None


def scan(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    priority_only: bool = False,
    groups: list[str] | None = None,
    resume: bool = True,
    max_groups: int | None = None,
) -> dict[str, Any]:
    """Scan many groups into the channel DB. Resumable via scan_state.json."""
    root = ensure_data_layout(root)
    blocked = _refuse_if_booth(root)
    if blocked:
        return blocked
    import_legacy(root)
    scan_id = f"scan_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
    target = groups or _ordered_groups(priority_only=priority_only, root=root)
    state = {"scan_id": scan_id, "done": [], "failed": [], "started_utc": _now_iso()}
    if resume and scan_state_path(root).is_file():
        try:
            prev = json.loads(scan_state_path(root).read_text(encoding="utf-8"))
            done = set(prev.get("done") or [])
            target = [g for g in target if g not in done]
            state["done"] = list(done)
            state["prior_scan_id"] = prev.get("scan_id")
        except Exception:
            pass
    if max_groups is not None:
        target = target[: int(max_groups)]

    con = connect_db(root)
    try:
        con.execute(
            """
            INSERT OR REPLACE INTO scans(scan_id, started_utc, instance_id, mode, channel_count, groups_done, notes)
            VALUES (?,?,?,?,?,?,?)
            """,
            (
                scan_id,
                state["started_utc"],
                instance_id,
                "priority" if priority_only else "full",
                0,
                "[]",
                f"queued={len(target)}",
            ),
        )
        con.commit()
    finally:
        con.close()

    results: list[dict[str, Any]] = []
    print(
        f"guide_catalog scan {scan_id}: {len(target)} parent groups queued",
        flush=True,
    )
    for gi, g in enumerate(target, start=1):
        print(f"[{gi}/{len(target)}] scanning parent {g!r} …", flush=True)
        try:
            from .farm_ops import emit

            emit(
                "guide_catalog_group",
                detail=g,
                instance_id=instance_id,
                ok=None,
                extra={"scan_id": scan_id},
                root=root,
            )
        except Exception:
            pass
        try:
            out = scan_group(g, instance_id=instance_id, root=root, scan_id=scan_id)
        except Exception as exc:  # noqa: BLE001
            out = {"ok": False, "group": g, "error": str(exc)}
        results.append(out)
        n_ch = int(out.get("channels") or 0)
        if out.get("ok"):
            state["done"].append(g)
            print(f"  ok {g!r} channels={n_ch}", flush=True)
        else:
            state["failed"].append({"group": g, "error": out.get("error")})
            print(f"  FAIL {g!r}: {out.get('error')}", flush=True)
        state["updated_utc"] = _now_iso()
        scan_state_path(root).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    con = connect_db(root)
    try:
        total = con.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        con.execute(
            """
            UPDATE scans SET finished_utc=?, channel_count=?, groups_done=?, notes=?
            WHERE scan_id=?
            """,
            (
                _now_iso(),
                total,
                json.dumps(state["done"]),
                json.dumps({"failed": state["failed"], "results": len(results)}),
                scan_id,
            ),
        )
        con.commit()
    finally:
        con.close()

    board = write_board(root)
    try:
        from .farm_ops import emit

        emit(
            "guide_catalog_scan",
            detail=f"groups={len(state['done'])} total_channels={board.get('channel_count')}",
            instance_id=instance_id,
            ok=True,
            extra={"scan_id": scan_id, "failed": state["failed"][:10]},
            root=root,
        )
    except Exception:
        pass
    return {
        "ok": True,
        "scan_id": scan_id,
        "groups_done": state["done"],
        "failed": state["failed"],
        "channel_count": board.get("channel_count"),
        "board": board.get("board"),
        "db": str(db_path(root)),
    }


def lookup(
    *,
    number: int | None = None,
    calls: str | None = None,
    network: str | None = None,
    market: str | None = None,
    group: str | None = None,
    q: str | None = None,
    limit: int = 25,
    root: Path | None = None,
    prefer_home: bool = True,
) -> list[dict[str, Any]]:
    """Query the channel DB for scheduling / open hints."""
    con = connect_db(root)
    try:
        clauses: list[str] = []
        args: list[Any] = []
        if number is not None:
            clauses.append("number=?")
            args.append(int(number))
        if calls:
            clauses.append("UPPER(calls)=?")
            args.append(calls.upper().strip())
        if network:
            clauses.append("UPPER(network)=?")
            args.append(network.upper().strip())
        if market:
            clauses.append("(UPPER(COALESCE(city,'')) LIKE ? OR UPPER(COALESCE(market,'')) LIKE ? OR UPPER(title) LIKE ?)")
            m = f"%{market.upper().strip()}%"
            args.extend([m, m, m])
        if group:
            clauses.append("group_name=?")
            args.append(group)
        if q:
            clauses.append("(UPPER(title) LIKE ? OR UPPER(COALESCE(calls,'')) LIKE ?)")
            qq = f"%{q.upper().strip()}%"
            args.extend([qq, qq])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        order = " demoted ASC, number ASC"
        if prefer_home and (calls or network):
            order = " demoted ASC, CASE WHEN UPPER(COALESCE(city,'')) LIKE '%ATLANTA%' THEN 0 WHEN UPPER(COALESCE(city,'')) LIKE '%BIRMINGHAM%' THEN 1 ELSE 2 END, number ASC"
        sql = f"SELECT * FROM channels{where} ORDER BY{order} LIMIT ?"
        args.append(int(limit))
        rows = con.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def best_local(network: str, *, market: str = "Atlanta", root: Path | None = None) -> dict[str, Any] | None:
    """Exact channel number for a market affiliate from the DB."""
    rows = lookup(network=network, market=market, limit=5, root=root, prefer_home=True)
    if rows:
        return rows[0]
    # Fallback to calls from HOME_FAILOVER without market filter.
    from .us_locals import HOME_FAILOVER

    net = network.upper()
    if net in HOME_FAILOVER:
        calls = HOME_FAILOVER[net]["home" if market.lower() == "atlanta" else "failover"]["calls"]
        rows = lookup(calls=calls, network=net, limit=3, root=root)
        return rows[0] if rows else None
    return None


def write_board(root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    con = connect_db(root)
    try:
        total = con.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        by_group = con.execute(
            """
            SELECT group_name, COUNT(*) AS n FROM channels
            GROUP BY group_name ORDER BY n DESC LIMIT 40
            """
        ).fetchall()
        locals_n = con.execute(
            "SELECT COUNT(*) FROM channels WHERE network IS NOT NULL AND calls IS NOT NULL"
        ).fetchone()[0]
        demoted_n = con.execute("SELECT COUNT(*) FROM channels WHERE demoted=1").fetchone()[0]
        samples = con.execute(
            """
            SELECT number, title, group_name, network, calls FROM channels
            WHERE network IS NOT NULL
            ORDER BY CASE WHEN UPPER(COALESCE(city,'')) LIKE '%ATLANTA%' THEN 0 ELSE 1 END, number
            LIMIT 12
            """
        ).fetchall()
        last_scan = con.execute(
            "SELECT scan_id, finished_utc, channel_count, mode FROM scans ORDER BY started_utc DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()

    state = {}
    if scan_state_path(root).is_file():
        try:
            state = json.loads(scan_state_path(root).read_text(encoding="utf-8"))
        except Exception:
            state = {}

    identity_line = ""
    try:
        from .open_identity import sync_open_identity

        ident = sync_open_identity(root)
        missing = ident.get("missing_guide_numbers") or []
        miss_ids = ", ".join(m.get("target_id", "?") for m in missing[:8]) or "none"
        identity_line = (
            f"- **Open identity:** {ident.get('targets')} targets / "
            f"{ident.get('aliases')} aliases / {ident.get('parents')} parents "
            f"(missing guide # for: {miss_ids})"
        )
    except Exception as exc:
        identity_line = f"- **Open identity:** sync failed ({exc})"

    lines = [
        "# Guide catalog",
        "",
        f"Checked `{_now_iso()}`",
        "",
        f"- **Channels in DB:** {total}",
        f"- **US locals parsed (network+calls):** {locals_n}",
        f"- **Demoted (Pluto/Tubi/Max packs):** {demoted_n}",
        identity_line,
        f"- **DB:** `{db_path(root)}`",
        f"- **Groups file:** `{groups_path(root)}` ({len(load_groups(root))} names)",
        "",
        "Open linears only via taught parent→child (`open_targets`). "
        "Search \"ESPN\" / ESPN+ SECTION are banned for those identities.",
        "",
    ]
    if last_scan:
        lines.append(
            f"- **Last scan:** `{last_scan['scan_id']}` mode={last_scan['mode']} "
            f"finished={last_scan['finished_utc']} count={last_scan['channel_count']}"
        )
        lines.append("")
    if state.get("done"):
        lines.append(f"- **Groups done (resume):** {len(state['done'])} — " + ", ".join(state["done"][:12]) + ("…" if len(state["done"]) > 12 else ""))
        lines.append("")
    lines.extend(
        [
            "## Sample locals (for schedule)",
            "",
            "| # | Title | Group | Net | Calls |",
            "|---:|---|---|---|---|",
        ]
    )
    for r in samples:
        lines.append(
            f"| {r['number']} | {r['title']} | {r['group_name'] or '—'} | "
            f"{r['network'] or '—'} | {r['calls'] or '—'} |"
        )
    lines.extend(
        [
            "",
            "## Top groups by count",
            "",
            "| Group | Channels |",
            "|---|---:|",
        ]
    )
    for r in by_group:
        lines.append(f"| {r['group_name'] or '(none)'} | {r['n']} |")
    lines.extend(
        [
            "",
            "## Commands",
            "",
            "```powershell",
            "python -m tools.windows_lab guide-catalog board",
            "python -m tools.windows_lab guide-catalog lookup --calls WSB",
            "python -m tools.windows_lab guide-catalog lookup --network ABC --market Atlanta",
            "python -m tools.windows_lab guide-catalog best-local --network ABC",
            "python -m tools.windows_lab guide-catalog scan --linear --instance Nougat32_1",
            "python -m tools.windows_lab guide-catalog daily --instance Nougat32_1",
            "python -m tools.windows_lab guide-catalog parent-census --instance Nougat32_1",
            "```",
            "",
            "Desk subroutine: `parent-census` fills every parent SECTION (missing-first).",
            "Daily tick runs census while must-have parents are thin; else `daily` at 05:05/06:05.",
            "",
        ]
    )
    path = board_path(root)
    path.write_text("\n".join(lines), encoding="utf-8")
    payload = {
        "checked_utc": _now_iso(),
        "channel_count": total,
        "locals_count": locals_n,
        "demoted_count": demoted_n,
        "board": str(path),
        "db": str(db_path(root)),
        "groups_done": state.get("done") or [],
    }
    (catalog_dir(root) / "latest.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def needs_daily_scan(root: Path | None = None) -> bool:
    """True if no successful scan finished today (UTC)."""
    con = connect_db(root)
    try:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        row = con.execute(
            """
            SELECT scan_id FROM scans
            WHERE finished_utc IS NOT NULL AND finished_utc LIKE ?
            ORDER BY finished_utc DESC LIMIT 1
            """,
            (f"{day}%",),
        ).fetchone()
        return row is None
    finally:
        con.close()


# Night phonebook walk (02:00–06:00 ET label window only). Never during day tape.
NIGHT_CATALOG_MIN_DAYS = 7


def night_chore_stamp_path(root: Path | None = None) -> Path:
    return catalog_dir(root) / "night_chore_stamp.json"


def night_catalog_due(root: Path | None = None, *, min_days: int = NIGHT_CATALOG_MIN_DAYS) -> bool:
    """True when the weekly label-window catalog chore is due.

    Day recording never asks this — desk only calls during overnight label.
    """
    path = night_chore_stamp_path(root)
    if not path.is_file():
        return True
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    last = str((raw or {}).get("utc") or "").strip()
    if not last:
        return True
    try:
        dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except ValueError:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age_s = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
    return age_s >= float(max(1, int(min_days))) * 86400.0


def mark_night_catalog(
    root: Path | None = None,
    *,
    ok: bool,
    mode: str,
    detail: dict[str, Any] | None = None,
) -> Path:
    """Stamp a night catalog attempt so day ticks never retry it."""
    path = night_chore_stamp_path(root)
    payload = {
        "utc": _now_iso(),
        "ok": bool(ok),
        "mode": str(mode or ""),
        "detail": detail or {},
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


# Parents the booth / open path must know before search. Thin = treat as missing.
CENSUS_MUST_HAVE = (
    "US NEWS",
    "US ENTERTAINMENT",
    "US SPORTS",
    "US CBS SECTION",
    "US NBC SECTION",
    "US FOX SECTION",
    "NBA SECTION",
    "NHL SECTION",
)
CENSUS_MIN_ROWS = 3


def _group_counts(root: Path | None = None) -> dict[str, int]:
    con = connect_db(root)
    try:
        rows = con.execute(
            "SELECT group_name, COUNT(*) FROM channels GROUP BY group_name"
        ).fetchall()
        return {str(g): int(n) for g, n in rows if g}
    finally:
        con.close()


def needs_parent_census(root: Path | None = None) -> bool:
    """True when required parent sections are missing/thin in the channel DB."""
    have = _group_counts(root)
    for g in CENSUS_MUST_HAVE:
        if have.get(g, 0) < CENSUS_MIN_ROWS:
            return True
    # Also if we have fewer than half of tv_groups represented at all.
    groups = load_groups(root)
    covered = sum(1 for g in groups if have.get(g, 0) >= CENSUS_MIN_ROWS)
    return covered < max(20, len(groups) // 3)


def _census_target_order(root: Path | None = None) -> list[str]:
    """Missing/thin first; must-have parents at the very front."""
    have = _group_counts(root)
    ordered = _ordered_groups(priority_only=False, root=root)
    thin = [g for g in ordered if have.get(g, 0) < CENSUS_MIN_ROWS]
    rich = [g for g in ordered if have.get(g, 0) >= CENSUS_MIN_ROWS]
    front = [g for g in CENSUS_MUST_HAVE if g in thin]
    rest_thin = [g for g in thin if g not in front]
    return front + rest_thin + rich


def _heal_between_groups(instance_id: str, root: Path) -> dict[str, Any]:
    """Clear dump thrash between parent sections without a full recover storm."""
    steps: list[str] = []
    try:
        inst = get_instance(instance_id, root)
        connect_adb(inst)
        steps.append("connect_adb")
        from .ui_dump import heal_adb_for_dump

        heal = heal_adb_for_dump(inst, root=root, allow_recover_streamers=False)
        steps.append(f"heal:{heal.get('heal') or heal.get('ok')}")
        # Land on All-channels rail so the next _open_group starts clean.
        adb(inst, ["shell", "input", "keyevent", "4"])
        time.sleep(0.35)
        steps.append("back")
        return {"ok": True, "steps": steps, "heal": heal}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "steps": steps}


def parent_census(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    force: bool = False,
    max_groups: int | None = None,
    resume: bool = True,
) -> dict[str, Any]:
    """Desk subroutine: walk every parent SECTION into guide_catalog.sqlite.

    - Missing/thin parents first (US NEWS / Entertainment before redoing ABC).
    - Heal ADB between groups; one retry on dump/rail fail.
    - Resumable via scan_state.json unless ``force``.
    - Does not search — parent→child open paths read this DB first.
    """
    root = ensure_data_layout(root)
    blocked = _refuse_if_booth(root)
    if blocked:
        return blocked
    blocked = _refuse_if_live_capture(
        instance_id, root=root, caller="guide_catalog.parent_census"
    )
    if blocked:
        return blocked
    import_legacy(root)
    if force and scan_state_path(root).is_file():
        scan_state_path(root).unlink()

    target = _census_target_order(root)
    if resume and scan_state_path(root).is_file() and not force:
        try:
            prev = json.loads(scan_state_path(root).read_text(encoding="utf-8"))
            done = set(prev.get("done") or [])
            # Only skip groups that actually gained rows.
            have = _group_counts(root)
            skip = {g for g in done if have.get(g, 0) >= CENSUS_MIN_ROWS}
            target = [g for g in target if g not in skip]
        except Exception:
            pass
    if max_groups is not None:
        target = target[: int(max_groups)]

    scan_id = f"census_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
    state: dict[str, Any] = {
        "scan_id": scan_id,
        "mode": "parent_census",
        "done": [],
        "failed": [],
        "thin": [],
        "started_utc": _now_iso(),
    }
    print(
        f"parent_census {scan_id}: {len(target)} parents queued "
        f"(must_have_missing={needs_parent_census(root)})",
        flush=True,
    )

    results: list[dict[str, Any]] = []
    for gi, g in enumerate(target, start=1):
        print(f"[{gi}/{len(target)}] parent {g!r}", flush=True)
        _heal_between_groups(instance_id, root)
        try:
            out = scan_group(g, instance_id=instance_id, root=root, scan_id=scan_id)
        except Exception as exc:  # noqa: BLE001
            out = {"ok": False, "group": g, "error": str(exc), "channels": 0}

        # One retry after heal when dump/rail dies or open lands 0 rows.
        err = str(out.get("error") or "")
        n_ch = int(out.get("channels") or 0)
        need_retry = (not out.get("ok")) or n_ch == 0
        if need_retry and (
            "dump" in err.lower()
            or "rail_scroll" in err
            or "epg_grid" in err
            or n_ch == 0
        ):
            print(f"  retry {g!r} after heal ({err or 'zero_channels'})", flush=True)
            _heal_between_groups(instance_id, root)
            time.sleep(1.0)
            try:
                out = scan_group(g, instance_id=instance_id, root=root, scan_id=scan_id)
            except Exception as exc:  # noqa: BLE001
                out = {"ok": False, "group": g, "error": str(exc), "channels": 0}
            n_ch = int(out.get("channels") or 0)

        results.append(out)
        if out.get("ok") and n_ch >= CENSUS_MIN_ROWS:
            state["done"].append(g)
            print(f"  ok {g!r} channels={n_ch}", flush=True)
        elif out.get("ok") and n_ch > 0:
            state["thin"].append({"group": g, "channels": n_ch})
            state["done"].append(g)
            print(f"  thin {g!r} channels={n_ch}", flush=True)
        else:
            state["failed"].append({"group": g, "error": out.get("error"), "channels": n_ch})
            print(f"  FAIL {g!r}: {out.get('error') or 'zero_channels'}", flush=True)

        state["updated_utc"] = _now_iso()
        scan_state_path(root).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    board = write_board(root)
    have = _group_counts(root)
    receipt = {
        "ok": True,
        "subroutine": "parent_census",
        "scan_id": scan_id,
        "groups_queued": len(target),
        "groups_done": state["done"],
        "thin": state["thin"],
        "failed": state["failed"],
        "channel_count": board.get("channel_count"),
        "must_have": {g: have.get(g, 0) for g in CENSUS_MUST_HAVE},
        "needs_parent_census": needs_parent_census(root),
        "db": str(db_path(root)),
        "board": board.get("board"),
        "checked_utc": _now_iso(),
    }
    (catalog_dir(root) / "parent_census_latest.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    try:
        from .farm_ops import emit

        emit(
            "guide_catalog_parent_census",
            detail=(
                f"done={len(state['done'])} fail={len(state['failed'])} "
                f"total={board.get('channel_count')}"
            ),
            instance_id=instance_id,
            ok=True,
            extra={
                "scan_id": scan_id,
                "must_have": receipt["must_have"],
                "failed": state["failed"][:12],
            },
            root=root,
        )
    except Exception:
        pass
    return receipt


_RAIL_SKIP = {
    "search",
    "favorites",
    "all channels",
    "tv",
    "settings",
    "tv guide",
}
# A clock or a weekday line is the guide header, not a parent.
_RAIL_CLOCK = re.compile(
    r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|^\d{1,2}:\d{2}|\d{1,2}:\d{2}\s*[—\-]\s*\d",
    re.I,
)


def _parent_name(text: str) -> bool:
    """A section title. A station row stays a station even when it sits at x 179."""
    if " | " in text or "DUMP_FAILED" in text:
        return False
    if text.lower() in _RAIL_SKIP or _RAIL_CLOCK.search(text):
        return False
    return True


def _rail_labels(ui: ET.Element | None) -> list[str]:
    """Parent names on the left rail. Grid rows (x past the rail) are not parents.

    With the parent column closed, station names move into that same x band.
    Those rows contain `` | `` and are not parents.
    """
    if ui is None:
        return []
    out: list[str] = []
    for node in ui.iter("node"):
        text = (node.attrib.get("text") or "").strip()
        box = _bounds(node.attrib.get("bounds") or "")
        if not text or box is None or len(text) < 3 or not _parent_name(text):
            continue
        x1, y1, x2, _y2 = box
        if x2 > 520 or y1 < 40 or x1 > 400:
            continue
        if text not in out:
            out.append(text)
    return out


def parent_column_open(ui: ET.Element | None) -> bool:
    """True when several real section names are in the left column.

    The corner header ``US NBC SECTION`` is not that column. Station rows
    are not that column, even when they sit at x 179.
    """
    return len(_rail_labels(ui)) >= 3


def _backs_for_parent_read(*, place: str, dump_ok: bool, labels: list[str]) -> int:
    """Fullscreen picture needs two Backs. Any readable guide needs one.

    An empty dump is the fullscreen picture. A station list or the player
    info bar has text, so one Back is enough. An open parent column needs none.
    """
    if len(labels) >= 3:
        return 0
    fullscreen = (not dump_ok) or place in {"dump_dead", "player_or_blank"}
    return 2 if fullscreen else 1


def _log_parent_refresh(root: Path, row: dict[str, Any]) -> None:
    path = root / "work" / "logs" / "parent_refresh.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def refresh_parent_groups(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Re-read parent section names from the left rail and replace the list.

    One guide visit. Does not open each section. The scheduled run refuses
    while that player is recording. ``force`` is the manual rerun: it reads
    the rail anyway and leaves the tape running. A thin read keeps the
    previous list.
    """
    root = ensure_data_layout(root)
    blocked = _refuse_if_booth(root)
    if blocked:
        _log_parent_refresh(root, {"utc": _now_iso(), "force": force, **blocked})
        return blocked
    if not force:
        blocked = _refuse_if_live_capture(
            instance_id, root=root, caller="guide_catalog.refresh_parent_groups"
        )
        if blocked:
            _log_parent_refresh(root, {"utc": _now_iso(), "force": force, **blocked})
            return blocked
    from .streamers_nav import _dump_ui_soft, _ensure_instance, atom_back, observe

    inst = _ensure_instance(instance_id, root)
    traj = datetime.now(timezone.utc).strftime("parents_%Y%m%dT%H%M%SZ")
    obs = observe(inst, root=root, traj_id=traj, step=0, tag="before")
    labels = _rail_labels(obs.get("ui"))
    planned = _backs_for_parent_read(
        place=str(obs.get("place") or ""),
        dump_ok=bool(obs.get("dump_ok")),
        labels=labels,
    )
    _log_parent_refresh(
        root,
        {
            "utc": _now_iso(),
            "step": "before",
            "place": obs.get("place"),
            "dump_ok": obs.get("dump_ok"),
            "dump_reason": obs.get("dump_reason"),
            "frame": obs.get("frame"),
            "backs_planned": planned,
            "left": labels[:12],
            "force": force,
            "recording": "left_running",
        },
    )
    backs = 0
    while backs < planned and len(labels) < 3:
        atom_back(inst)
        backs += 1
        obs = observe(inst, root=root, traj_id=traj, step=backs, tag=f"after_back_{backs}")
        labels = _rail_labels(obs.get("ui"))
        _log_parent_refresh(
            root,
            {
                "utc": _now_iso(),
                "step": "after_back",
                "backs": backs,
                "planned": planned,
                "place": obs.get("place"),
                "dump_ok": obs.get("dump_ok"),
                "frame": obs.get("frame"),
                "left": labels[:12],
                "recording": "left_running",
            },
        )
    if len(labels) < 3:
        out = {
            "ok": False,
            "error": "parent_column_closed",
            "seen": len(labels),
            "kept": len(load_groups(root)),
            "sample": labels[:12],
            "backs": backs,
            "force": force,
            "recording": "left_running",
        }
        _log_parent_refresh(root, {"utc": _now_iso(), **out})
        return out
    probe = root / "work" / "guide_catalog" / traj
    probe.mkdir(parents=True, exist_ok=True)
    seen: list[str] = []
    # Column center is x 307 (bounds 140–474). Top of the rail, then down.
    for _ in range(4):
        adb(inst, ["shell", "input", "swipe", "307", "280", "307", "720", "240"])
        time.sleep(0.15)
    quiet = 0
    for i in range(24):
        ui = _dump_ui_soft(inst, probe / f"rail_{i:02d}.xml", caller="refresh_parents")
        batch = _rail_labels(ui)
        added = [label for label in batch if label not in seen]
        for label in added:
            seen.append(label)
        _log_parent_refresh(
            root,
            {
                "utc": _now_iso(),
                "step": "rail",
                "i": i,
                "added": added[:12],
                "batch": batch[:8],
                "seen": len(seen),
                "recording": "left_running",
            },
        )
        if len(batch) < 3:
            _log_parent_refresh(
                root,
                {
                    "utc": _now_iso(),
                    "step": "stop",
                    "why": "left_column_lost",
                    "i": i,
                    "seen": len(seen),
                },
            )
            break
        if not added:
            quiet += 1
            if quiet >= 3:
                break
        else:
            quiet = 0
        adb(inst, ["shell", "input", "swipe", "307", "720", "307", "280", "240"])
        time.sleep(0.2)
    previous = load_groups(root)
    if len(seen) < 15:
        out = {
            "ok": False,
            "error": "thin_rail",
            "seen": len(seen),
            "kept": len(previous),
            "sample": seen[:12],
            "force": force,
            "recording": "left_running",
        }
        _log_parent_refresh(root, {"utc": _now_iso(), **out})
        return out
    payload = {
        "collected_utc": _now_iso(),
        "playlist": "ohush",
        "kind": "tv_groups",
        "count": len(seen),
        "groups": seen,
        "via": "left_rail",
    }
    groups_path(root).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out = {
        "ok": True,
        "count": len(seen),
        "added": [g for g in seen if g not in previous],
        "dropped": [g for g in previous if g not in seen],
        "force": force,
        "recording": "left_running",
    }
    _log_parent_refresh(root, {"utc": _now_iso(), **out})
    return out


def kick_parent_refresh(root: Path | None = None) -> dict[str, Any]:
    """Start one rail refresh if the parent list is older than 24 hours.

    The caller is the label window, when recording is already off. A lock
    stops the desk tick from starting a second copy.
    """
    root = ensure_data_layout(root)
    if not groups_stale(root):
        return {"ok": True, "skipped": True, "reason": "fresh"}
    lock = catalog_dir(root) / "parent_refresh.lock"
    try:
        if lock.is_file():
            started = datetime.fromisoformat(
                json.loads(lock.read_text(encoding="utf-8")).get("utc")
            )
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - started.astimezone(timezone.utc)).total_seconds() / 3600.0
            if age_h < 0.5:
                return {"ok": True, "skipped": True, "reason": "already_started"}
    except (OSError, ValueError, TypeError):
        pass
    lock.write_text(
        json.dumps({"utc": _now_iso()}) + "\n",
        encoding="utf-8",
    )
    import os
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[2]
    subprocess_kwargs: dict[str, Any] = {
        "cwd": str(repo),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        subprocess_kwargs["creationflags"] = 0x08000000
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "tools.windows_lab.guide_catalog", "refresh-parents"],
        **subprocess_kwargs,
    )
    return {"ok": True, "started": True, "pid": proc.pid}


def daily(
    *,
    instance_id: str = DEFAULT_INSTANCE,
    root: Path | None = None,
    force: bool = False,
    linear: bool = True,
) -> dict[str, Any]:
    """Once-a-day catalog refresh.

    Prefer ``parent_census`` when required SECTION parents are missing/thin.
    Otherwise linear All-channels number scroll (fills gaps by number).
    """
    root = ensure_data_layout(root)
    blocked = _refuse_if_booth(root)
    if blocked:
        return blocked
    blocked = _refuse_if_live_capture(
        instance_id, root=root, caller="guide_catalog.daily"
    )
    if blocked:
        return blocked
    if not force and not needs_daily_scan(root) and not needs_parent_census(root):
        board = write_board(root)
        return {"ok": True, "skipped": True, "reason": "already_scanned_today", **board}
    # Incomplete parent hierarchy → census first (orchestrator open looks up parent→child).
    if force or needs_parent_census(root):
        return parent_census(
            instance_id=instance_id,
            root=root,
            force=force,
            resume=not force,
        )
    if linear:
        import_legacy(root)
        scan_id = f"daily_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
        out = scan_linear(instance_id=instance_id, root=root, scan_id=scan_id, max_swipes=500)
        board = write_board(root)
        try:
            from .farm_ops import emit

            emit(
                "guide_catalog_daily",
                detail=f"linear channels={out.get('channels')} total={board.get('channel_count')}",
                instance_id=instance_id,
                ok=bool(out.get("ok")),
                extra={"scan_id": scan_id, **{k: out.get(k) for k in ("channels", "passes", "error")}},
                root=root,
            )
        except Exception:
            pass
        return {"ok": bool(out.get("ok")), "mode": "linear", **out, **board}
    if scan_state_path(root).is_file() and force:
        scan_state_path(root).unlink()
    return scan(instance_id=instance_id, root=root, priority_only=True, resume=not force)


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Streamers guide channel number database")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("board", help="Write GUIDE_CATALOG.md")
    sub.add_parser("import-legacy", help="Seed from streamers_guide_channels.json")
    sc = sub.add_parser("scan", help="Scan groups into SQLite")
    sc.add_argument("--instance", default=DEFAULT_INSTANCE)
    sc.add_argument("--priority", action="store_true", help="Booth/national groups first")
    sc.add_argument("--group", action="append", default=[], help="Only these groups")
    sc.add_argument("--max-groups", type=int, default=None)
    sc.add_argument("--no-resume", action="store_true")
    sc.add_argument(
        "--linear",
        action="store_true",
        help="Scroll All-channels number gutter (full census, no section taps)",
    )
    sc.add_argument("--max-swipes", type=int, default=400)
    rp = sub.add_parser(
        "refresh-parents",
        help="Re-read parent names. Refuses while that player is recording",
    )
    rp.add_argument("--instance", default=DEFAULT_INSTANCE)
    rr = sub.add_parser(
        "rerun",
        help="Re-read parent names now, even while a tape is recording",
    )
    rr.add_argument("--instance", default=DEFAULT_INSTANCE)
    dy = sub.add_parser("daily", help="Once-per-day priority scan")
    dy.add_argument("--instance", default=DEFAULT_INSTANCE)
    dy.add_argument("--force", action="store_true")
    dy.add_argument(
        "--groups-only",
        action="store_true",
        help="Scan priority SECTION groups instead of linear All-channels",
    )
    pc = sub.add_parser(
        "parent-census",
        help="Desk subroutine: scan every parent SECTION into the channel DB",
    )
    pc.add_argument("--instance", default=DEFAULT_INSTANCE)
    pc.add_argument("--force", action="store_true", help="Ignore resume; rescan thin/done")
    pc.add_argument("--max-groups", type=int, default=None)
    pc.add_argument(
        "--no-resume",
        action="store_true",
        help="Do not skip groups already rich in the DB",
    )
    lk = sub.add_parser("lookup", help="Query channel DB")
    lk.add_argument("--number", type=int)
    lk.add_argument("--calls")
    lk.add_argument("--network")
    lk.add_argument("--market")
    lk.add_argument("--group")
    lk.add_argument("--q")
    lk.add_argument("--limit", type=int, default=25)
    bl = sub.add_parser("best-local", help="Best Atlanta/Alabama affiliate number")
    bl.add_argument("--network", required=True)
    bl.add_argument("--market", default="Atlanta")
    sub.add_parser(
        "sync-identity",
        help="Rebuild parents/open_targets/aliases (one correct path per linear)",
    )
    ri = sub.add_parser("resolve", help="Resolve token → taught open path")
    ri.add_argument("token", help="ESPN / ESPN_US / US: ESPN / FOX_NEWS_US …")
    args = p.parse_args(argv)

    if args.cmd == "board":
        print(json.dumps(write_board(), indent=2))
        return 0
    if args.cmd == "import-legacy":
        print(json.dumps(import_legacy(), indent=2))
        write_board()
        return 0
    if args.cmd == "scan":
        if args.linear:
            out = scan_linear(
                instance_id=args.instance,
                max_swipes=int(args.max_swipes),
            )
        else:
            out = scan(
                instance_id=args.instance,
                priority_only=bool(args.priority),
                groups=list(args.group) or None,
                resume=not bool(args.no_resume),
                max_groups=args.max_groups,
            )
        print(json.dumps(out, indent=2)[:4000])
        return 0 if out.get("ok") else 2
    if args.cmd in ("refresh-parents", "rerun"):
        out = refresh_parent_groups(
            instance_id=args.instance,
            force=args.cmd == "rerun",
        )
        print(json.dumps(out, indent=2, default=str)[:4000])
        return 0 if out.get("ok") else 2
    if args.cmd == "daily":
        out = daily(
            instance_id=args.instance,
            force=bool(args.force),
            linear=not bool(args.groups_only),
        )
        print(json.dumps(out, indent=2)[:4000])
        return 0 if out.get("ok") else 2
    if args.cmd == "parent-census":
        out = parent_census(
            instance_id=args.instance,
            force=bool(args.force),
            max_groups=args.max_groups,
            resume=not bool(args.no_resume or args.force),
        )
        print(json.dumps(out, indent=2, default=str)[:5000])
        return 0 if out.get("ok") else 2
    if args.cmd == "lookup":
        rows = lookup(
            number=args.number,
            calls=args.calls,
            network=args.network,
            market=args.market,
            group=args.group,
            q=args.q,
            limit=args.limit,
        )
        print(json.dumps({"ok": True, "count": len(rows), "rows": rows}, indent=2))
        return 0
    if args.cmd == "best-local":
        row = best_local(args.network, market=args.market)
        print(json.dumps({"ok": bool(row), "channel": row}, indent=2))
        return 0 if row else 2
    if args.cmd == "sync-identity":
        from .open_identity import sync_open_identity

        out = sync_open_identity()
        write_board()
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    if args.cmd == "resolve":
        from .open_identity import resolve_open_identity

        out = resolve_open_identity(args.token)
        print(json.dumps({"ok": bool(out), "identity": out}, indent=2, default=str))
        return 0 if out else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
