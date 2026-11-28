"""EPG vs SECTION-rail detection — stuck-guide root cause."""

from __future__ import annotations

from tools.windows_lab.guide_catalog import _section_rail_chrome, _ui_is_epg_grid


def test_epg_with_group_header_is_epg() -> None:
    # Real stuck-scan dump: US SPORTS is the EPG header, not the left rail.
    texts = [
        "NFL Live  ᴸᶦᵛᵉ",
        "04:00 — 05:00 PM",
        "17 min",
        "US SPORTS",
        "34",
        "US: FOX SPORTS 1",
        "UEFA Nations League Soccer : Denmark vs. Norway ᴸᶦᵛᵉ",
        "35",
        "US: FOX SPORTS 2",
        "First Things First  ᴸᶦᵛᵉ",
    ]
    assert _ui_is_epg_grid(texts) is True


def test_true_section_rail_is_not_epg() -> None:
    texts = [
        "All channels",
        "Favorites",
        "US SPORTS",
        "US ENTERTAINMENT",
        "NBA SECTION",
        "NHL SECTION",
        "MAX SPORTS",
    ]
    assert _ui_is_epg_grid(texts) is False


def test_single_live_us_row_is_epg() -> None:
    texts = [
        "College Basketball : Notre Dame vs. Florida ᴸᶦᵛᵉ",
        "04:30 — 06:30 PM",
        "US SPORTS",
        "23",
        "US: COURT SPORTS NETWORK",
    ]
    assert _ui_is_epg_grid(texts) is True
    assert _section_rail_chrome(texts) is False


def test_section_rail_chrome() -> None:
    texts = [
        "All channels",
        "Favorites",
        "US SPORTS",
        "US ENTERTAINMENT",
        "NBA SECTION",
        "NHL SECTION",
    ]
    assert _section_rail_chrome(texts) is True
    assert _ui_is_epg_grid(texts) is False


def test_dma_fox_section_epg_is_not_rail() -> None:
    # Live dump that blocked NBA SECTION open — FOX SECTION header + DMA rows.
    texts = [
        "Fox 5 News at 5:00  ᴺᵉʷ",
        "05:00 — 06:00 PM",
        "15 min",
        "US FOX SECTION",
        "Tue, Nov 17, 5:45 PM",
        "193",
        "WI | Milwaukee | FOX WITI",
        "FOX 6 News at 4  ᴺᵉʷ",
        "194",
        "WI | WAUSAU | FOX - WZAW",
    ]
    assert _ui_is_epg_grid(texts) is True
    assert _section_rail_chrome(texts) is False


def test_left_nav_many_parents_is_rail_even_with_peek() -> None:
    texts = [
        "Search",
        "TV",
        "Movies",
        "US SPORTS",
        "US MOVIES",
        "US NEWS",
        "US KIDS",
        "US ABC SECTION",
        "US CBS SECTION",
        "US FOX SECTION",
        "NBA SECTION",
    ]
    assert _section_rail_chrome(texts) is True
