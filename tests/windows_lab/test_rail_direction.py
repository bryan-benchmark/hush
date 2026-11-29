"""Parent-column scroll follows the collected list, top to bottom."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.streamers_nav import rail_scroll_direction

# Same order the guide uses. US SPORTS is above the locals, Roku, and Canada.
ORDER = [
    "HOLIDAY SECTION",
    "US ENTERTAINMENT",
    "US SPORTS",
    "US ABC SECTION",
    "US FOX SECTION",
    "ROKU TV",
    "PLUTO U.S.A.",
    "CAN ENTERTAINMENT",
]


def test_sports_is_above_roku() -> None:
    assert (
        rail_scroll_direction(
            ["ROKU TV", "PLUTO U.S.A.", "CAN ENTERTAINMENT"],
            "US SPORTS",
            ORDER,
        )
        == "up"
    )


def test_sports_is_below_the_top() -> None:
    assert (
        rail_scroll_direction(
            ["HOLIDAY SECTION", "US ENTERTAINMENT"],
            "US SPORTS",
            ORDER,
        )
        == "down"
    )


def test_visible_target_stays() -> None:
    assert (
        rail_scroll_direction(
            ["US ENTERTAINMENT", "US SPORTS", "US ABC SECTION"],
            "US SPORTS",
            ORDER,
        )
        == "here"
    )


def test_section_suffix_matches() -> None:
    assert (
        rail_scroll_direction(
            ["ROKU TV", "PLUTO U.S.A."],
            "US FOX",
            ORDER,
        )
        == "up"
    )


def test_unknown_name_starts_at_the_top() -> None:
    assert rail_scroll_direction(["ROKU TV"], "ESPN PLUS", ORDER) == "top"
    assert rail_scroll_direction([], "US SPORTS", ORDER) == "top"
