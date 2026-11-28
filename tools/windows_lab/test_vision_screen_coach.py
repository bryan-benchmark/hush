"""Vision screen coach — allowlist + trigger gate (no Ollama required)."""

from __future__ import annotations

from tools.windows_lab.vision_screen_coach import (
    ALLOWED_TRIGGERS,
    coach_frame,
    validate_hint,
)


def test_trigger_gate_refuses_desk_tick(tmp_path) -> None:
    # No image needed — trigger check is first.
    out = coach_frame(
        tmp_path / "missing.png",
        trigger="desk_tick",
        root=tmp_path,
    )
    assert out.get("ok") is False
    assert "trigger_not_allowed" in str(out.get("error") or "")


def test_allowed_triggers_are_narrow() -> None:
    assert ALLOWED_TRIGGERS == {
        "heartbeat_fail",
        "nav_route_start",
        "nav_atom_fail",
        "start_record_nav",
    }


def test_validate_hint_accepts_tnt_entertainment() -> None:
    hint = validate_hint(
        {
            "place": "epg_grid",
            "parent": "US ENTERTAINMENT",
            "child_or_query": "US: TNT",
            "next_atom": "back",
            "confidence": 0.8,
            "detail": "stuck in ABC EPG",
        },
        goal_parent="US ENTERTAINMENT",
        goal_child="US: TNT",
    )
    assert hint["accepted"] is True
    assert hint["parent"] == "US ENTERTAINMENT"
    assert hint["child_or_query"] == "US: TNT"
    assert hint["next_atom"] == "back"


def test_validate_hint_rejects_hallucinated_parent() -> None:
    hint = validate_hint(
        {
            "place": "section_rail",
            "parent": "MADE UP SPORTS",
            "child_or_query": "US: TNT",
            "next_atom": "open_section",
            "confidence": 0.9,
        },
        goal_parent="US ENTERTAINMENT",
        goal_child="US: TNT",
    )
    # Hallucinated parent dropped; open_section without parent → none.
    assert hint["parent"] == "US ENTERTAINMENT"  # falls back to goal
    assert hint["accepted"] is True
    assert hint["next_atom"] == "open_section"


def test_validate_hint_rejects_unknown_atom_and_low_conf() -> None:
    bad_atom = validate_hint(
        {
            "place": "player",
            "parent": None,
            "child_or_query": None,
            "next_atom": "click_xy_999",
            "confidence": 0.99,
        }
    )
    assert bad_atom["next_atom"] == "none"
    assert bad_atom["accepted"] is False

    low = validate_hint(
        {
            "place": "section_rail",
            "parent": "US SPORTS",
            "child_or_query": "US: ESPN",
            "next_atom": "open_row",
            "confidence": 0.1,
        },
        goal_child="US: ESPN",
    )
    assert low["accepted"] is False
    assert low["reject_reason"] == "low_confidence"


def test_tnt_alias_maps_to_goal_child() -> None:
    hint = validate_hint(
        {
            "place": "section_grid",
            "parent": "US ENTERTAINMENT",
            "child_or_query": "TNT",
            "next_atom": "open_row",
            "confidence": 0.7,
        },
        goal_parent="US ENTERTAINMENT",
        goal_child="US: TNT",
    )
    assert hint["child_or_query"] == "US: TNT"
    assert hint["accepted"] is True
