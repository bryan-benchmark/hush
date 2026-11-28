"""Schedule research — small grid, slim schema, coverage gates."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout

ET = ZoneInfo("America/New_York")


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from tools.windows_lab import config as wl_config

    monkeypatch.setattr(wl_config, "load_env_local", lambda: None)
    ensure_data_layout(root)
    return root


def _top(
    rank: int,
    title: str,
    channel: str,
    viewers: float,
    *,
    nielsen: float | None = None,
    basis: str = "none",
) -> dict:
    return {
        "rank": rank,
        "title": title,
        "channel_id": channel,
        "expected_viewers_m": viewers,
        "nielsen_viewers_m": nielsen,
        "nielsen_basis": basis if nielsen is not None else "none",
        "sources": ["https://example.com/listings"],
        "parents": ["US FOX SECTION"],
        "guide_row": title,
    }


def _sample_briefing(*, n_slots: int = 12, horizon_hours: int = 6) -> dict:
    start = datetime(2026, 11, 26, 19, 0, tzinfo=ET)
    slots = []
    for i in range(n_slots):
        st = start + timedelta(minutes=30 * i)
        en = st + timedelta(minutes=30)
        slots.append(
            {
                "start_et": st.isoformat(),
                "end_et": en.isoformat(),
                "top": [
                    _top(1, "The Floor", "FOX", 8.8),
                    _top(2, "ABC World News Tonight", "ABC", 6.0),
                    _top(3, "Local news", "CBS", 3.0),
                ],
            }
        )
    return {
        "source": "openai_responses",
        "researched_utc": "2026-11-26T23:00:00Z",
        "horizon_hours": horizon_hours,
        "slot_minutes": 30,
        "top_per_slot": 3,
        "now_et": start.isoformat(),
        "slots": slots,
        "notes": [],
    }


def test_accepts_full_6h_grid() -> None:
    from tools.windows_lab.schedule_research import validate_research

    out = validate_research(_sample_briefing())
    assert out["ok"] is True
    assert out["n_slots"] == 12


def test_rejects_sparse_6h() -> None:
    from tools.windows_lab.schedule_research import validate_research

    out = validate_research(_sample_briefing(n_slots=4, horizon_hours=6))
    assert out["ok"] is False
    assert any("need>=" in v for v in out["violations"])


def test_normalize_keeps_game_off_its_usual_weekday() -> None:
    from tools.windows_lab.schedule_research import validate_research

    raw = _sample_briefing()
    raw["slots"][0]["top"][0]["title"] = "Sunday Night Football: Chiefs at Bills"
    raw["slots"][1]["top"][0]["title"] = "Thursday Night Football: Bears at Eagles"
    out = validate_research(raw)
    assert out["ok"] is True
    assert out.get("normalized") is True
    titles0 = " ".join(
        str(r.get("title") or "") for r in (out["slots"][0].get("top") or [])
    ).casefold()
    titles1 = " ".join(
        str(r.get("title") or "") for r in (out["slots"][1].get("top") or [])
    ).casefold()
    assert "sunday night football" in titles0
    assert "thursday night football" in titles1
    assert not any("weekday" in v for v in out.get("violations") or [])


def test_prompt_is_short_and_clear() -> None:
    from tools.windows_lab.schedule_research import (
        DEFAULT_TOP_PER_SLOT,
        _system_prompt,
        _user_prompt,
    )

    assert DEFAULT_TOP_PER_SLOT == 5
    system = _system_prompt()
    user = _user_prompt(
        {
            "now_et": "2026-11-26T19:00:00-05:00",
            "horizon_hours": 48,
            "slot_minutes": 30,
            "top_per_slot": 5,
        }
    )
    blob = f"{system}\n{user}".casefold()
    assert "schema:" not in blob  # API schema owns the shape
    assert "confidence" not in blob
    assert "preempt" not in blob
    assert "fallon" not in blob  # no per-show hunting in the prompt
    assert "kimmel" not in blob
    assert "on air" in blob
    assert "allowlist" not in blob
    assert "nielsen" in blob
    assert "top_per_slot: 5" in user
    assert "horizon_hours: 48" in user
    assert "96" in user  # 48h * 2 half-hours
    assert "2026-11-26T19:00:00-05:00" in user
    assert "start_et:\n2026" not in user  # range form, not 96-line list
    assert len(system) < 900


def test_normalize_keeps_any_channel_and_dedupes() -> None:
    from tools.windows_lab.schedule_research import normalize_briefing

    raw = _sample_briefing(n_slots=12, horizon_hours=6)
    raw["top_per_slot"] = 5
    raw["slots"][0]["top"] = [
        _top(1, "Football Night in America", "NBC", 1.0),
        _top(2, "B", "NBC", 9.0),  # dupe + higher viewers
        _top(3, "Broncos at Steelers", "Prime Video", 12.0),
        _top(4, "D", "CBS", 2.0),
        _top(5, "E", "ABC", 5.0),  # out of order vs CBS
    ]
    out = normalize_briefing(raw)
    top0 = out["slots"][0]["top"]
    chs = [r["channel_id"] for r in top0]
    assert chs == ["Prime Video", "NBC", "ABC", "CBS"]
    assert not any(r.get("fill") for r in top0)
    titles = " ".join(str(r.get("title") or "") for r in top0).casefold()
    assert "football night in america" not in titles
    assert "broncos at steelers" in titles


def test_dual_pack_skips_same_game() -> None:
    from tools.windows_lab.demand_sessions import dual_pack

    pack = dual_pack(
        [
            {
                "title": "NFL Football : Chicago Bears at Detroit Lions Live",
                "channel_id": "CBS_LOCAL_FLAGSHIP",
                "openable": True,
            },
            {
                "title": "NFL Football : Chicago Bears at Detroit Lions",
                "channel_id": "ABC_LOCAL_FLAGSHIP",
                "openable": True,
            },
            {
                "title": "Football Night in America",
                "channel_id": "NBC_LOCAL_FLAGSHIP",
                "openable": True,
            },
        ],
        k=2,
    )
    assert [p["channel_id"] for p in pack] == [
        "CBS_LOCAL_FLAGSHIP",
        "NBC_LOCAL_FLAGSHIP",
    ]


def test_prime_video_is_assigned() -> None:
    from tools.windows_lab.demand_sessions import dual_pack, stamp_openability

    prime = stamp_openability(
        {
            "channel_id": "Prime Video",
            "title": "Broncos at Steelers",
            "expected_viewers_m": 17.0,
        }
    )
    assert prime["openable"] is True
    assert prime["channel_id"] == "PRIME_VIDEO"
    assert prime["schedule_parent"] == "NFL T"
    assert prime["schedule_parents"] == ["NFL T", "NFL A", "NFL Y"]
    named = stamp_openability(
        {
            "channel_id": "Prime Video",
            "title": "NBA Cup: Lakers at Spurs",
            "parents": ["AMAZON SPORTS", "NBA SECTION"],
            "guide_row": "AMZN 38",
            "expected_viewers_m": 3.4,
        }
    )
    assert named["schedule_parent"] == "AMAZON SPORTS"
    assert named["schedule_parents"] == ["AMAZON SPORTS", "NBA SECTION"]
    assert named["schedule_guide_row"] == "AMZN 38"
    assert "open_block_reason" not in prime
    pack = dual_pack(
        [
            prime,
            stamp_openability(
                {"channel_id": "ABC", "title": "Florida at Florida State", "expected_viewers_m": 5.2}
            ),
        ],
        k=2,
    )
    assert [p["channel_id"] for p in pack] == ["PRIME_VIDEO", "ABC_LOCAL_FLAGSHIP"]


def test_overlay_keeps_full_horizon() -> None:
    from tools.windows_lab.demand_sessions import overlay_gpt_slots

    base = [
        {
            "start_et": "2026-11-26T19:00:00-05:00",
            "dual_pack": [{"channel_id": "ABC_LOCAL_FLAGSHIP"}],
            "top": [
                {"channel_id": "ABC_LOCAL_FLAGSHIP", "expected_viewers_m": 2.0},
                {"channel_id": "CBS_LOCAL_FLAGSHIP", "expected_viewers_m": 1.5},
            ],
        },
        {
            "start_et": "2026-11-26T19:30:00-05:00",
            "dual_pack": [{"channel_id": "FOX_NEWS_US"}],
            "top": [{"channel_id": "FOX_NEWS_US", "expected_viewers_m": 1.0}],
        },
    ]
    gpt = [
        {
            "start_et": "2026-11-26T19:00:00-05:00",
            "top": [
                {
                    "channel_id": "NBC",
                    "title": "Primetime",
                    "expected_viewers_m": 9.0,
                }
            ],
        }
    ]
    out, n = overlay_gpt_slots(base, gpt)
    assert len(out) == 2 and n == 1
    assert out[0]["ladder_kept"] is True
    pack_ids = [p["channel_id"] for p in out[0]["dual_pack"]]
    assert pack_ids[0] == "NBC_LOCAL_FLAGSHIP"
    assert len(pack_ids) == 2  # filled second seat from ladder
    assert "ABC_LOCAL_FLAGSHIP" in pack_ids or "CBS_LOCAL_FLAGSHIP" in pack_ids
    # Second half-hour untouched.
    assert out[1]["dual_pack"][0]["channel_id"] == "FOX_NEWS_US"
