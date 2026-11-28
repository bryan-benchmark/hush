"""Unit tests: owner DPAD / Back×2 stack — depth from place, never Back×3."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.streamers_dpad_stack import (  # noqa: E402
    BACK_GAP_S,
    ENTER_GAP_S,
    MAX_BACKS_STAY_ON_TV,
    STACK_CHANNEL_CHILD,
    STACK_FULLSCREEN,
    STACK_HOME,
    STACK_LEFT_NAV,
    STACK_PARENT_RAIL,
    backs_to_channel_child,
    backs_to_parent_rail,
    back_n,
    classify_stack,
    recipe_open_linear,
)


def test_back_gap_is_half_second() -> None:
    assert abs(BACK_GAP_S - 0.50) < 1e-9


def test_max_backs_stay_on_tv_is_two() -> None:
    assert MAX_BACKS_STAY_ON_TV == 2


def test_classify_fullscreen_player_chrome() -> None:
    texts = ["Stereo", "0 ms", "Channels list", "Multiview", "Info"]
    assert classify_stack(texts, "player") == STACK_FULLSCREEN


def test_classify_fullscreen_with_now_playing_chip() -> None:
    """Player dump can show US: ESPN as now-playing — still fullscreen."""
    texts = [
        "College GameDay",
        "US: ESPN",
        "HD",
        "60 FPS",
        "STEREO",
        "TV guide",
        "Channels list",
        "Multiview",
    ]
    assert classify_stack(texts, "player") == STACK_FULLSCREEN


def test_classify_channel_child_us_espn() -> None:
    texts = [
        "------- US SPORTS -------",
        "US: ESPN",
        "US: ESPN 2",
        "US: ESPN U",
        "All channels",
    ]
    assert classify_stack(texts, "section_grid") == STACK_CHANNEL_CHILD


def test_classify_parent_rail_all_channels() -> None:
    texts = [
        "All channels",
        "Favorites",
        "US SPORTS",
        "US NEWS",
        "US ENTERTAINMENT",
        "US DOCUMENTARY",
    ]
    assert classify_stack(texts, "guide_rail") == STACK_PARENT_RAIL


def test_classify_epg_us_rows_are_channel_child() -> None:
    texts = [
        "US: CHICAGO SPORTS NETWORK PLUS",
        "US: COURT SPORTS NETWORK",
        "US: DAZN RINGSIDE",
        "TV guide",
    ]
    assert classify_stack(texts, "guide_rail") == STACK_CHANNEL_CHILD


def test_holiday_dashed_is_not_channel_child() -> None:
    texts = [
        "Favorites",
        "All channels",
        "-------HOLIDAY SECTION-------",
        "HOLIDAY SECTION",
        "US ENTERTAINMENT",
        "US SPORTS",
    ]
    assert classify_stack(texts, "section_grid") == STACK_PARENT_RAIL


def test_classify_home() -> None:
    texts = ["Popular Games", "My Games"]
    assert classify_stack(texts, "bluestacks_home") == STACK_HOME


def test_backs_from_fullscreen_to_parent_is_two() -> None:
    assert backs_to_parent_rail(STACK_FULLSCREEN) == 2


def test_backs_from_child_to_parent_is_one() -> None:
    assert backs_to_parent_rail(STACK_CHANNEL_CHILD) == 1


def test_backs_from_parent_is_zero() -> None:
    assert backs_to_parent_rail(STACK_PARENT_RAIL) == 0


def test_backs_from_home_refuses() -> None:
    assert backs_to_parent_rail(STACK_HOME) == -1


def test_backs_to_child_from_fullscreen_is_one() -> None:
    assert backs_to_channel_child(STACK_FULLSCREEN) == 1


def test_backs_to_child_from_parent_not_by_back() -> None:
    # Parent → child is Enter, not Back
    assert backs_to_channel_child(STACK_PARENT_RAIL) == 0


def test_recipe_never_asks_three_backs() -> None:
    rec = recipe_open_linear(parent="US SPORTS", child="US: ESPN")
    assert rec[0] == {
        "op": "back_to",
        "target": STACK_PARENT_RAIL,
        "gap_s": BACK_GAP_S,
    }
    # Depth table alone never yields 3
    for stack in (STACK_FULLSCREEN, STACK_CHANNEL_CHILD, STACK_PARENT_RAIL):
        n = backs_to_parent_rail(stack)
        assert n <= 2


def test_recipe_parent_enter_child_enter_fullscreen() -> None:
    rec = recipe_open_linear(parent="US SPORTS", child="US: ESPN")
    ops = [s["op"] for s in rec]
    assert ops == [
        "back_to",
        "focus_parent",
        "enter",
        "focus_child",
        "enter",
        "enter",
    ]
    assert rec[1]["parent"] == "US SPORTS"
    assert rec[3]["child"] == "US: ESPN"
    assert rec[-1]["expect"] == STACK_FULLSCREEN


def test_back_n_caps_at_two() -> None:
    inst = {"adb_serial": "127.0.0.1:5555"}
    calls: list[str] = []

    def fake_adb(_inst, args, timeout=10):  # noqa: ARG001
        calls.append(args[-1])
        return MagicMock()

    with patch("tools.windows_lab.streamers_dpad_stack.adb", side_effect=fake_adb):
        with patch("tools.windows_lab.streamers_dpad_stack.time.sleep"):
            out = back_n(inst, 99, gap_s=0.01)
    assert out["backs"] == 2
    assert calls.count("4") == 2


def test_back_n_zero_issues_nothing() -> None:
    inst = {"adb_serial": "127.0.0.1:5555"}
    with patch("tools.windows_lab.streamers_dpad_stack.adb") as mock_adb:
        with patch("tools.windows_lab.streamers_dpad_stack.time.sleep"):
            out = back_n(inst, 0)
    assert out["backs"] == 0
    mock_adb.assert_not_called()


def test_search_left_nav_not_backable_for_tv_recipe() -> None:
    texts = ["Search", "Search History", "Recent"]
    stack = classify_stack(texts, "search_ui")
    assert stack == STACK_LEFT_NAV
    assert backs_to_parent_rail(stack) == -1


def test_backs_budget_table_is_complete() -> None:
    """Owner table: FS→2, child→1, parent→0; home refuses."""
    assert backs_to_parent_rail(STACK_FULLSCREEN) == 2
    assert backs_to_channel_child(STACK_FULLSCREEN) == 1
    assert backs_to_parent_rail(STACK_CHANNEL_CHILD) == 1
    assert backs_to_channel_child(STACK_CHANNEL_CHILD) == 0
    assert backs_to_parent_rail(STACK_PARENT_RAIL) == 0
    assert backs_to_parent_rail(STACK_HOME) == -1
    assert backs_to_parent_rail(STACK_LEFT_NAV) == -1


def test_recipe_enter_gaps_match_doctrine() -> None:
    rec = recipe_open_linear(parent="US SPORTS", child="US: ESPN")
    enters = [s for s in rec if s["op"] == "enter"]
    assert len(enters) == 3  # into section, select child, fullscreen
    assert all(s.get("gap_s") == ENTER_GAP_S for s in enters)
    assert rec[0].get("gap_s") == BACK_GAP_S
