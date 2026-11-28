"""Crash-sheet / blocked_overlay must not classify as ready guide."""

from __future__ import annotations

from tools.windows_lab.streamers_recover import classify, _looks_blocked_overlay


def test_unexpected_shutdown_is_blocked_not_guide() -> None:
    texts = [
        "Favorites",
        "All channels",
        "NFL TEAMS/CHANNELS",
        "NFL A",
        "Error",
        "Unexpected shutdown. Please send a problem report.",
        "Close",
        "Report a problem",
        "No channels.",
    ]
    assert _looks_blocked_overlay(texts) is True
    assert classify(texts) == "blocked_overlay"


def test_guide_without_modal_stays_guide() -> None:
    texts = [
        "Favorites",
        "All channels",
        "NFL TEAMS/CHANNELS",
        "NFL A",
        "US SPORTS",
        "US: ESPN",
    ]
    assert _looks_blocked_overlay(texts) is False
    assert classify(texts) == "guide"


def test_no_channels_section_is_empty_section() -> None:
    texts = [
        "Favorites",
        "All channels",
        "NFL A",
        "No channels.",
        "06:00 AM",
    ]
    assert classify(texts) == "empty_section"
