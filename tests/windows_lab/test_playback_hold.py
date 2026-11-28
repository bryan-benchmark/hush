"""A settled picture stays up until the schedule names a different channel."""

from pathlib import Path

from tools.windows_lab.schedule_walk import (
    _miss_email_text,
    _picture_up,
    _row_xy,
    note_playback_hold,
    playback_hold,
)


def test_fullscreen_hold_matches_this_channel_only(tmp_path: Path) -> None:
    note_playback_hold(
        "Nougat32",
        "FOX_LOCAL_FLAGSHIP",
        kind="fullscreen",
        chosen="AL | BIRMINGHAM | FOX - WBRC",
        parent="US FOX SECTION",
        root=tmp_path,
    )
    held = playback_hold("Nougat32", "FOX_LOCAL_FLAGSHIP", root=tmp_path)
    assert held is not None
    assert held["reason"] == "fullscreen_hold"
    assert held["ok"] is True
    assert playback_hold("Nougat32", "ABC_LOCAL_FLAGSHIP", root=tmp_path) is None


def test_saved_row_spot_and_the_fullscreen_email() -> None:
    assert _row_xy({"tap": {"xy": [520, 610]}}) == (520, 610)
    assert _row_xy({"tap": {}}) is None
    missed = _miss_email_text(
        "Nougat32",
        parent="US FOX SECTION",
        child="AL | BIRMINGHAM | FOX - WBRC",
        detail="no_allowed_row",
        minutes=15,
    )
    picture = _miss_email_text(
        "Nougat32",
        parent="US FOX SECTION",
        child="AL | BIRMINGHAM | FOX - WBRC",
        detail="double_tap_target_missing",
        minutes=15,
    )
    assert "could not find" in missed
    assert "did not go fullscreen" in picture
    assert "could not find" not in picture


def test_empty_dump_after_the_tap_counts_as_the_picture() -> None:
    assert _picture_up({"place": "player"}, {"ok": False}) is True
    assert _picture_up({"place": "dump_dead"}, {"ok": True}) is True
    assert _picture_up({"place": "dump_dead"}, {"ok": False}) is False
    assert _picture_up({"place": "section_grid"}, {"ok": True}) is False
