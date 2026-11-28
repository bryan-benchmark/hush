"""Checkpoint A — session ladder from listings + catalogs."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.demand_sessions import score_sessions

ET = ZoneInfo("America/New_York")


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_score_prefers_live_nfl_over_daytime(data_root: Path) -> None:
    now = datetime.now(tz=ET).replace(hour=20, minute=30, second=0, microsecond=0)
    start = now - timedelta(minutes=10)
    later = now + timedelta(hours=20)
    sessions = [
        {
            "session_id": "day",
            "title": "Daytime filler",
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "start_et": later.isoformat(),
            "end_et": (later + timedelta(hours=1)).isoformat(),
            "start_utc": later.astimezone().isoformat(),
            "end_utc": (later + timedelta(hours=1)).astimezone().isoformat(),
            "roi_band": "daytime_tv",
            "source": "fixture",
        },
        {
            "session_id": "nfl",
            "title": "Thursday Night Football",
            "channel_id": "ESPN_US",
            "start_et": start.isoformat(),
            "end_et": (start + timedelta(hours=3)).isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": (start + timedelta(hours=3)).astimezone().isoformat(),
            "roi_band": "live_nfl",
            "source": "fixture",
        },
    ]
    ranked = score_sessions(sessions, root=data_root, now=now)
    assert ranked[0]["channel_id"] == "ESPN_US"
    assert ranked[0]["urgency_label"] == "live_now"


def test_slot_ladder_top10_per_30m(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    now = datetime(2026, 11, 23, 16, 5, tzinfo=ET)
    sessions = []
    for i, (cid, band, title) in enumerate(
        [
            ("ESPN_US", "live_nfl", "Monday Night Football"),
            ("CNN_US", "news_cable", "CNN Live"),
            ("ABC_LOCAL_FLAGSHIP", "primetime_network", "ABC Prime"),
            ("CBS_LOCAL_FLAGSHIP", "news_cable", "CBS Evening"),
        ]
    ):
        start = now.replace(hour=20, minute=0) if "Football" in title else now.replace(minute=0)
        end = start + timedelta(hours=3)
        sessions.append(
            {
                "session_id": f"s{i}",
                "title": title,
                "channel_id": cid,
                "start_et": start.isoformat(),
                "end_et": end.isoformat(),
                "start_utc": start.astimezone().isoformat(),
                "end_utc": end.astimezone().isoformat(),
                "roi_band": band,
                "source": "fixture",
            }
        )
    slots = build_slot_ladders(
        sessions, root=data_root, now=now, horizon_hours=6, slot_minutes=30, top_n=10
    )
    assert 12 <= len(slots) <= 13  # 6h / 30m (+ partial current slot)
    # 20:00 slot should put MNF first
    evening = next(s for s in slots if s["label"].endswith("20:00"))
    assert evening["top"][0]["channel_id"] == "ESPN_US"
    assert evening["top"][0]["title"] == "Monday Night Football"
    assert float(evening["top"][0].get("expected_viewers_m") or 0) >= 10.0


def test_viewer_trends_mnf_beats_studio(data_root: Path) -> None:
    from tools.windows_lab.viewer_trends import match_expected_viewers

    mnf = match_expected_viewers(
        title="Monday Night Football", channel_id="ESPN_US", start_et_hour=20, root=data_root
    )
    studio = match_expected_viewers(
        title="NFL Live", channel_id="ESPN_US", start_et_hour=15, root=data_root
    )
    assert mnf["expected_viewers_m"] > studio["expected_viewers_m"]


def test_audience_beats_band_and_free_channel_name(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    start = datetime(2026, 11, 26, 13, 0, tzinfo=ET)
    end = start + timedelta(hours=3)
    sessions = [
        {
            "session_id": "news",
            "title": "Local news",
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "start_et": start.isoformat(),
            "end_et": end.isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": end.astimezone().isoformat(),
            "roi_band": "live_nfl",
            "expected_viewers_m": 1.2,
            "source": "tvmaze",
        },
        {
            "session_id": "game",
            "title": "Thanksgiving game",
            "channel_id": "CBS",
            "start_et": start.isoformat(),
            "end_et": end.isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": end.astimezone().isoformat(),
            "roi_band": "not_a_real_band",
            "expected_viewers_m": 18.0,
            "source": "tvmaze",
        },
    ]
    slots = build_slot_ladders(
        sessions,
        root=data_root,
        now=start + timedelta(minutes=5),
        horizon_hours=1,
        slot_minutes=30,
        top_n=10,
    )
    assert slots[0]["top"][0]["title"] == "Thanksgiving game"
    assert slots[0]["top"][0]["channel_id"] == "CBS_LOCAL_FLAGSHIP"
    assert slots[0]["dual_pack"][0]["channel_id"] == "CBS_LOCAL_FLAGSHIP"


def test_nfl_on_cbs_beats_same_channel_news(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    start = datetime(2026, 11, 26, 13, 0, tzinfo=ET)
    end = start + timedelta(hours=3)
    sessions = [
        {
            "session_id": "news",
            "title": "CBS News 24/7",
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "start_et": start.isoformat(),
            "end_et": end.isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": end.astimezone().isoformat(),
            "roi_band": "daytime_tv",
            "source": "tvmaze",
        },
        {
            "session_id": "nfl",
            "title": "NFL on CBS",
            "channel_id": "CBS_LOCAL_FLAGSHIP",
            "start_et": start.isoformat(),
            "end_et": end.isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": end.astimezone().isoformat(),
            "roi_band": "daytime_tv",
            "source": "tvmaze",
        },
        {
            "session_id": "abc",
            "title": "ABC News Live",
            "channel_id": "ABC_LOCAL_FLAGSHIP",
            "start_et": start.isoformat(),
            "end_et": end.isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": end.astimezone().isoformat(),
            "roi_band": "news_cable",
            "source": "tvmaze",
        },
    ]
    slots = build_slot_ladders(
        sessions,
        root=data_root,
        now=start + timedelta(minutes=5),
        horizon_hours=1,
        slot_minutes=30,
        top_n=10,
    )
    pack = [p["channel_id"] for p in slots[0]["dual_pack"]]
    assert slots[0]["top"][0]["title"] == "NFL on CBS"
    assert slots[0]["top"][0]["roi_band"] == "live_nfl"
    assert pack[0] == "CBS_LOCAL_FLAGSHIP"


def test_catalog_does_not_erase_listing(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    start = datetime(2026, 11, 26, 20, 0, tzinfo=ET)
    sessions = [
        {
            "session_id": "traitors",
            "title": "The Traitors",
            "channel_id": "NBC_LOCAL_FLAGSHIP",
            "start_et": start.isoformat(),
            "end_et": (start + timedelta(hours=2)).isoformat(),
            "start_utc": start.astimezone().isoformat(),
            "end_utc": (start + timedelta(hours=2)).astimezone().isoformat(),
            "roi_band": "appointment_reality",
            "source": "major_programs",
            "expected_viewers_m": 4.0,
        },
        {
            "session_id": "snf",
            "title": "NBC Sunday Night Football",
            "channel_id": "NBC_LOCAL_FLAGSHIP",
            "start_et": (start + timedelta(minutes=20)).isoformat(),
            "end_et": (start + timedelta(hours=3)).isoformat(),
            "start_utc": (start + timedelta(minutes=20)).astimezone().isoformat(),
            "end_utc": (start + timedelta(hours=3)).astimezone().isoformat(),
            "roi_band": "live_nfl",
            "source": "tvmaze",
        },
    ]
    slots = build_slot_ladders(
        sessions,
        root=data_root,
        now=start + timedelta(minutes=5),
        horizon_hours=1,
        slot_minutes=30,
        top_n=10,
    )
    titles = [r["title"] for r in slots[0]["top"]]
    assert "NBC Sunday Night Football" in titles
    assert "The Traitors" not in titles
    assert slots[0]["dual_pack"][0]["title"] == "NBC Sunday Night Football"


def test_thin_slot_gets_fill_and_dual_pack(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    now = datetime(2026, 11, 23, 14, 5, tzinfo=ET)
    # Only one real session → fill should pad + dual_pack length 2
    sessions = [
        {
            "session_id": "only",
            "title": "CNN daytime",
            "channel_id": "CNN_US",
            "start_et": now.replace(minute=0).isoformat(),
            "end_et": (now + timedelta(hours=2)).isoformat(),
            "start_utc": now.replace(minute=0).astimezone().isoformat(),
            "end_utc": (now + timedelta(hours=2)).astimezone().isoformat(),
            "roi_band": "news_cable",
            "source": "fixture",
        }
    ]
    slots = build_slot_ladders(
        sessions, root=data_root, now=now, horizon_hours=1, slot_minutes=30, top_n=10
    )
    assert slots[0]["filled_n"] >= 1
    assert len(slots[0]["top"]) >= 4
    assert len(slots[0]["dual_pack"]) == 2
    assert all(p.get("openable") for p in slots[0]["dual_pack"])


def test_checkpoint_a_chunks_feed_dual_pack(data_root: Path) -> None:
    """A done = dual_pack becomes timeline chunks for the board."""
    from tools.windows_lab.demand_sessions import (
        build_slot_ladders,
        chunks_from_checkpoint_a,
    )

    now = datetime(2026, 11, 23, 14, 5, tzinfo=ET)
    sessions = [
        {
            "session_id": "a",
            "title": "FOX News",
            "channel_id": "FOX_NEWS_US",
            "start_et": now.replace(minute=0).isoformat(),
            "end_et": (now + timedelta(hours=2)).isoformat(),
            "start_utc": now.replace(minute=0).astimezone().isoformat(),
            "end_utc": (now + timedelta(hours=2)).astimezone().isoformat(),
            "roi_band": "news_cable",
            "source": "fixture",
        },
        {
            "session_id": "b",
            "title": "CNN",
            "channel_id": "CNN_US",
            "start_et": now.replace(minute=0).isoformat(),
            "end_et": (now + timedelta(hours=2)).isoformat(),
            "start_utc": now.replace(minute=0).astimezone().isoformat(),
            "end_utc": (now + timedelta(hours=2)).astimezone().isoformat(),
            "roi_band": "news_cable",
            "source": "fixture",
        },
    ]
    slots = build_slot_ladders(
        sessions, root=data_root, now=now, horizon_hours=1, slot_minutes=30, top_n=10
    )
    chunks = chunks_from_checkpoint_a(slots, max_streams=2)
    assert chunks
    assert chunks[0]["from_checkpoint_a"] is True
    assert chunks[0]["block_id"] == "checkpoint_a"
    assert len(chunks[0]["channels"]) == 2
    pack_ids = {p["channel_id"] for p in slots[0]["dual_pack"]}
    assert set(chunks[0]["channels"]) == pack_ids


def test_stabilize_holds_fungible_local_across_chunks() -> None:
    """GPT dual_pack must pass through — no local_settle_hold rewrite."""
    from tools.windows_lab.demand_sessions import stabilize_local_seat_channels

    chunks = [
        {
            "channels": ["ABC_LOCAL_FLAGSHIP", "CBS_LOCAL_FLAGSHIP"],
            "dual_pack": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "daytime_tv"},
                {"channel_id": "CBS_LOCAL_FLAGSHIP", "roi_band": "daytime_tv"},
            ],
            "why": "slot0",
        },
        {
            "channels": ["ABC_LOCAL_FLAGSHIP", "NBC_LOCAL_FLAGSHIP"],
            "dual_pack": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "daytime_tv"},
                {"channel_id": "NBC_LOCAL_FLAGSHIP", "roi_band": "daytime_tv"},
            ],
            "why": "slot1",
        },
        {
            "channels": ["ABC_LOCAL_FLAGSHIP", "FOX_LOCAL_FLAGSHIP"],
            "dual_pack": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "primetime_network"},
                {
                    "channel_id": "FOX_LOCAL_FLAGSHIP",
                    "roi_band": "live_competition",
                    "title": "The Masked Singer",
                },
            ],
            "why": "slot2 appointment",
        },
    ]
    out = stabilize_local_seat_channels(chunks)
    assert out[1]["channels"][1] == "NBC_LOCAL_FLAGSHIP"
    assert not out[1].get("local_settle_hold")
    assert out[2]["channels"][1] == "FOX_LOCAL_FLAGSHIP"


def test_stabilize_refuses_duplicate_local_seats() -> None:
    from tools.windows_lab.demand_sessions import stabilize_local_seat_channels

    chunks = [
        {
            "channels": ["ABC_LOCAL_FLAGSHIP", "CBS_LOCAL_FLAGSHIP"],
            "dual_pack": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "local_news"},
                {"channel_id": "CBS_LOCAL_FLAGSHIP", "roi_band": "local_news"},
            ],
        },
        {
            # Seat0 stays ABC; seat1 wants to keep prior ABC from a bad prior —
            # simulate prior seat1==ABC colliding with seat0.
            "channels": ["ABC_LOCAL_FLAGSHIP", "NBC_LOCAL_FLAGSHIP"],
            "dual_pack": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "local_news"},
                {"channel_id": "NBC_LOCAL_FLAGSHIP", "roi_band": "local_news"},
            ],
        },
    ]
    # Force a collide case: prev seat1 was ABC (same as seat0).
    chunks[0]["channels"] = ["FOX_NEWS_US", "ABC_LOCAL_FLAGSHIP"]
    chunks[0]["dual_pack"] = [
        {"channel_id": "FOX_NEWS_US", "roi_band": "news_cable"},
        {"channel_id": "ABC_LOCAL_FLAGSHIP", "roi_band": "local_news"},
    ]
    out = stabilize_local_seat_channels(chunks)
    assert out[1]["channels"][0] == "ABC_LOCAL_FLAGSHIP"
    # Must not rewrite seat1 back to ABC (duplicate of seat0).
    assert out[1]["channels"][1] == "NBC_LOCAL_FLAGSHIP"
    assert len(set(c.upper() for c in out[1]["channels"])) == 2


def test_estimated_audience_uses_the_trends_file(data_root: Path) -> None:
    now = datetime(2026, 11, 26, 13, 0, tzinfo=ET)
    end = now + timedelta(hours=3)
    scored = score_sessions(
        [
            {
                "title": "Quiz Show Nobody Watches",
                "channel_id": "CBS_LOCAL_FLAGSHIP",
                "audience_basis": "estimated",
                "expected_viewers_m": 40,
                "start_et": now.isoformat(),
                "end_et": end.isoformat(),
                "source": "llm_research",
            },
            {
                "title": "Quiz Show Cited",
                "channel_id": "NBC_LOCAL_FLAGSHIP",
                "audience_basis": "cited",
                "expected_viewers_m": 9.5,
                "start_et": now.isoformat(),
                "end_et": end.isoformat(),
                "source": "llm_research",
            },
        ],
        root=data_root,
        now=now,
    )
    by_title = {s["title"]: s for s in scored}
    assert by_title["Quiz Show Nobody Watches"]["expected_viewers_m"] == 1.2
    assert by_title["Quiz Show Cited"]["expected_viewers_m"] == 9.5


def test_named_channels_keep_their_seats(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    now = datetime(2026, 11, 26, 13, 0, tzinfo=ET)
    end = now + timedelta(hours=2)
    sessions = []
    for i in range(12):
        sessions.append(
            {
                "title": f"Cable special {i}",
                "channel_id": f"CABLE_{i}",
                "expected_viewers_m": 30,
                "start_et": now.isoformat(),
                "end_et": end.isoformat(),
                "source": "tvmaze",
            }
        )
    sessions.append(
        {
            "title": "CBS game",
            "channel_id": "CBS",
            "expected_viewers_m": 5,
            "start_et": now.isoformat(),
            "end_et": end.isoformat(),
            "source": "tvmaze",
        }
    )
    sessions.append(
        {
            "title": "NBC game",
            "channel_id": "NBC",
            "expected_viewers_m": 4,
            "start_et": now.isoformat(),
            "end_et": end.isoformat(),
            "source": "tvmaze",
        }
    )
    slots = build_slot_ladders(
        sessions,
        root=data_root,
        horizon_hours=1,
        now=now,
        max_streams=2,
        fill_thin=False,
    )
    pack = [p["channel_id"] for p in slots[0]["dual_pack"]]
    assert pack == ["CABLE_0", "CABLE_1"]
    assert all(p.get("openable") for p in slots[0]["dual_pack"])


def test_second_seat_fills_when_one_channel_is_open_twice(data_root: Path) -> None:
    from tools.windows_lab.demand_sessions import build_slot_ladders

    now = datetime(2026, 11, 26, 22, 0, tzinfo=ET)
    end = now + timedelta(hours=2)
    sessions = [
        {
            "title": "Night game",
            "channel_id": "NBC",
            "expected_viewers_m": 31,
            "audience_basis": "cited",
            "start_et": now.isoformat(),
            "end_et": end.isoformat(),
            "source": "llm_research",
        },
        {
            "title": "Also NBC",
            "channel_id": "NBC",
            "expected_viewers_m": 19,
            "start_et": now.isoformat(),
            "end_et": end.isoformat(),
            "source": "tvmaze",
        },
    ]
    slots = build_slot_ladders(
        sessions, root=data_root, horizon_hours=1, now=now, max_streams=2
    )
    pack = [p["channel_id"] for p in slots[0]["dual_pack"]]
    assert pack[0] == "NBC_LOCAL_FLAGSHIP"
    assert len(pack) == 2
    assert pack[1] != "NBC_LOCAL_FLAGSHIP"


def test_unmapped_listing_stays_on_the_ladder(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import demand_sessions as ds

    monkeypatch.setattr(
        ds,
        "_now_et",
        lambda: datetime(2026, 11, 26, 10, 0, tzinfo=ET),
    )

    def fake_fetch(root, days=3, force=False):
        del root, days, force
        return {
            "events": [
                {
                    "title": "Hallmark Movie",
                    "network": "Hallmark Channel",
                    "start_utc": "2026-11-26T18:00:00+00:00",
                    "runtime_min": 120,
                    "genres": [],
                    "source": "tvmaze",
                }
            ]
        }

    monkeypatch.setattr(
        "tools.windows_lab.listings_enrich.fetch_listings", fake_fetch
    )
    out = ds.discover_sessions(
        root=data_root, include_listings=True, horizon_hours=48
    )
    row = next(s for s in out["sessions"] if s.get("title") == "Hallmark Movie")
    assert row["channel_id"] == "HALLMARK CHANNEL"
    assert row.get("openable") is True
    assert row.get("open_via") == "schedule_walk"

def test_soft_extend_keeps_nfl_past_hard_end(data_root: Path) -> None:
    """Cited NFL end is soft: keep CBS seated until the next CBS show or +2h."""
    from tools.windows_lab.demand_sessions import (
        build_slot_ladders,
        soft_extend_live_sports_ends,
    )

    kick = datetime(2026, 11, 26, 13, 0, tzinfo=ET)
    hard_end = datetime(2026, 11, 26, 16, 0, tzinfo=ET)
    news = datetime(2026, 11, 26, 18, 30, tzinfo=ET)
    sessions = soft_extend_live_sports_ends(
        [
            {
                "title": "NFL on CBS (Thanksgiving Game)",
                "channel_id": "CBS_LOCAL_FLAGSHIP",
                "expected_viewers_m": 30.0,
                "audience_basis": "cited",
                "roi_band": "live_nfl",
                "start_et": kick.isoformat(),
                "end_et": hard_end.isoformat(),
                "start_utc": kick.astimezone().isoformat(),
                "end_utc": hard_end.astimezone().isoformat(),
                "source": "llm_research",
            },
            {
                "title": "CBS Evening News",
                "channel_id": "CBS_LOCAL_FLAGSHIP",
                "expected_viewers_m": 4.5,
                "audience_basis": "cited",
                "roi_band": "news_cable",
                "start_et": news.isoformat(),
                "end_et": (news + timedelta(minutes=30)).isoformat(),
                "start_utc": news.astimezone().isoformat(),
                "end_utc": (news + timedelta(minutes=30)).astimezone().isoformat(),
                "source": "llm_research",
            },
        ]
    )
    nfl = next(s for s in sessions if "NFL" in str(s.get("title")))
    assert nfl.get("soft_end") is True
    assert nfl["end_et"].startswith("2026-11-26T18:00")  # hard end + 2h cap

    now = datetime(2026, 11, 26, 17, 0, tzinfo=ET)
    slots = build_slot_ladders(
        sessions, root=data_root, horizon_hours=1, now=now, max_streams=2, fill_thin=True
    )
    pack = [p["channel_id"] for p in slots[0]["dual_pack"]]
    assert pack[0] == "CBS_LOCAL_FLAGSHIP"
    assert not any(p.get("fill") and p.get("channel_id") == "CBS_LOCAL_FLAGSHIP" for p in slots[0]["dual_pack"])
