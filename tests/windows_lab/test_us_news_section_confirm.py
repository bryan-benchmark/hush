"""US NEWS open must not be rejected as wrong locals (FOX NEWS / CNN abort)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.streamers_nav import (
    _guide_rail_ready,
    _section_label_visible,
    _section_open_confirmed,
    _still_on_wrong_locals,
    channel_pack_open,
    pack_blocks_parent,
    parent_rail_visible,
)


def test_us_news_grid_with_cable_children_is_confirmed():
    texts = [
        "No information",
        "01:00 — 02:00 PM",
        "US NEWS",
        "Wed, Nov 18, 1:23 PM",
        "9",
        "US: BLOOMBERG",
        "Bloomberg Balance of Power",
        "12",
        "US: C-SPAN",
        "US: FOX NEWS",
        "US: CNN",
    ]
    assert _section_open_confirmed(texts, "US NEWS") is True
    assert _still_on_wrong_locals(texts, want_section="US NEWS") is False


def test_us_fox_section_still_wrong_for_news():
    texts = [
        "US FOX SECTION",
        "Local news, weather, and sports.",
        "GA | Atlanta | FOX WAGA",
        "Fox 5 News at Noon",
    ]
    assert _still_on_wrong_locals(texts, want_section="US NEWS") is True


def test_local_section_rail_label_matches_stripped_want():
    """Rail shows ``US CBS SECTION``; routes ask for stripped ``US CBS``."""
    from tools.windows_lab.streamers_nav import atom_tap_all_channels

    texts = [
        "US ENTERTAINMENT",
        "US SPORTS",
        "US NEWS",
        "US ABC SECTION",
        "US CBS SECTION",
        "US NBC SECTION",
        "College Football : Tulsa at Texas-San Antonio",
    ]
    assert _section_label_visible(texts, "US CBS") is True
    assert _section_label_visible(texts, "US CBS SECTION") is True
    assert _guide_rail_ready(texts, need_section="US CBS") is True
    assert _guide_rail_ready(texts, need_section="US CBS SECTION") is True
    # Rail label + sports grid is NOT an open CBS section (no DMA children).
    assert _section_open_confirmed(texts + ["US: ESPN", "26"], "US CBS") is False
    # Real section grid: DMA / LAT children under the parent.
    cbs_grid = texts + ["NY | New York | CBS WCBS", "LAT: CBS"]
    assert _section_open_confirmed(cbs_grid, "US CBS") is True
    # Already-visible local parent must skip scroll (do not wander to Sports).
    obs = {"texts": texts, "ui": None, "place": "guide_rail"}
    out = atom_tap_all_channels(
        {},
        obs,
        need_us_sports=False,
        need_section="US CBS SECTION",
    )
    assert out.get("ok") is True
    assert out.get("skipped") is True


def test_local_dma_grid_is_not_wrong_locals():
    """Inside US CBS SECTION, DMA rows must not trip wrong_locals poison."""
    texts = [
        "US CBS SECTION",
        "AL | HUNTSVILLE | CBS - WHNT",
        "College Football : Nebraska at Iowa",
        "AL | Mobile | CBS WKRG",
    ]
    assert _section_open_confirmed(texts, "US CBS SECTION") is True
    assert _still_on_wrong_locals(texts, want_section="US CBS SECTION") is False
    # ABC's name on the rail beside a CBS list is not an open ABC section.
    # That list needs Back to the parent rail before ABC can be selected.
    from tools.windows_lab.streamers_nav import _needs_back_to_parent

    cbs_with_abc_rail = texts + ["US ABC SECTION", "AK | FAIRBANKS | CBS"]
    assert _section_open_confirmed(cbs_with_abc_rail, "US ABC SECTION") is False
    assert _needs_back_to_parent(cbs_with_abc_rail, "US ABC SECTION") is True
    assert _needs_back_to_parent(texts, "US CBS SECTION") is False


def test_amazon_rows_mean_the_pack_is_still_open():
    amazon = [
        "All channels",
        "AMAZON SPORTS",
        "AMZN 38 | 9:30 PM ET - Lakers vs Spurs",
    ]
    assert channel_pack_open(amazon) is True
    assert channel_pack_open(["Favorites", "All channels", "US FOX SECTION"]) is False
    assert channel_pack_open(["MAX-US 050 | No event available"]) is True
    # Left menu already open, MAX rows still up: FOX is not this pack.
    menu_and_max = [
        "All channels",
        "HOLIDAY SECTION",
        "NFL T",
        "MAX-US 001 | 5:00 PM",
    ]
    assert pack_blocks_parent(menu_and_max, "US FOX SECTION") is True
    assert parent_rail_visible(menu_and_max) is True
    assert parent_rail_visible(amazon) is True
    assert parent_rail_visible(["AMZN 38 | 9:30 PM ET - Lakers vs Spurs"]) is False
    assert parent_rail_visible(["US ABC SECTION", "AMZN 35 | 8:30 PM ET"]) is True
    assert pack_blocks_parent(amazon, "AMAZON SPORTS") is False
    assert pack_blocks_parent(["US FOX SECTION", "AL | BIRMINGHAM | FOX"], "US FOX SECTION") is False
