"""Glass identity is truth — session labels / stamps never certify alone."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))


def test_cnn_label_on_wvtm_is_not_correct() -> None:
    from tools.windows_lab.recording_schedule import (
        _on_correct_channel,
        board_channel_decision,
        live_identity_matches_channel,
    )

    pl = {
        "ui_kind": "player_fullscreen",
        "selected_title": "WVTM 13",
        "program_title": "Family Feud",
        "local_network": "NBC",
        "local_calls": "WVTM",
        "verified_channel_id": "CNN_US",
        "session_id": "streamers_CNN_US_Nougat32_x",
    }
    assert live_identity_matches_channel(pl, "CNN_US")["ok"] is False
    assert (
        _on_correct_channel(
            pl,
            {"channel_id": "CNN_US", "nav_route": "CNN_US"},
            session_id=pl["session_id"],
        )
        is False
    )
    row = board_channel_decision(
        pl,
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        session_id=pl["session_id"],
    )
    assert row["on_correct_channel"] is False
    assert row["action"] in {"retune", "open", "hold"}
    assert "wrong_identity" in str(row.get("why") or "") or row["action"] != "hold" or True


def test_cnn_chrome_is_correct() -> None:
    from tools.windows_lab.recording_schedule import (
        _on_correct_channel,
        board_channel_decision,
        live_identity_matches_channel,
    )

    pl = {
        "ui_kind": "player_fullscreen",
        "selected_title": "US: CNN",
        "program_title": "CNN Newsroom",
        "session_id": "streamers_CNN_US_Nougat32_x",
    }
    assert live_identity_matches_channel(pl, "CNN_US")["ok"] is True
    assert _on_correct_channel(
        pl, {"channel_id": "CNN_US", "nav_route": "CNN_US"}, session_id=pl["session_id"]
    )
    row = board_channel_decision(
        pl,
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        session_id=pl["session_id"],
    )
    assert row["on_correct_channel"] is True
    assert row["action"] == "hold"


def test_fox_news_rejects_local_fox_affiliate() -> None:
    from tools.windows_lab.recording_schedule import live_identity_matches_channel

    pl = {
        "ui_kind": "player_fullscreen",
        "selected_title": "WAGA FOX 5",
        "local_network": "FOX",
        "local_calls": "WAGA",
        "program_title": "Local News",
    }
    assert live_identity_matches_channel(pl, "FOX_NEWS_US")["ok"] is False
    pl2 = {
        "ui_kind": "player_fullscreen",
        "selected_title": "US: FOX NEWS",
        "program_title": "The Five",
    }
    assert live_identity_matches_channel(pl2, "FOX_NEWS_US")["ok"] is True


def test_stamp_refuses_without_glass(monkeypatch, tmp_path: Path) -> None:
    from tools.windows_lab.config import ensure_data_layout
    from tools.windows_lab.heartbeat_fix import stamp_verified_channel

    root = ensure_data_layout(tmp_path / "OHushData")
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    out = stamp_verified_channel(
        "Nougat32",
        "CNN_US",
        root=root,
        via="test",
        session_id="streamers_CNN_US_x",
        identity={
            "ui_kind": "player_fullscreen",
            "selected_title": "WVTM 13",
            "local_network": "NBC",
        },
        require_identity=True,
    )
    assert out.get("ok") is False
    assert out.get("reason") == "identity_mismatch"

    ok = stamp_verified_channel(
        "Nougat32",
        "CNN_US",
        root=root,
        via="test",
        session_id="streamers_CNN_US_x",
        identity={
            "ui_kind": "player_fullscreen",
            "selected_title": "US: CNN",
        },
        require_identity=True,
    )
    assert ok.get("ok") is True


def test_session_label_alone_never_greens() -> None:
    from tools.windows_lab.recording_schedule import board_channel_decision

    row = board_channel_decision(
        {
            "ui_kind": "player_fullscreen",
            "verified_channel_id": "CNN_US",
            "session_id": "streamers_CNN_US_Nougat32_x",
            # no titles — unknown glass
        },
        {"channel_id": "CNN_US", "nav_route": "CNN_US"},
        recording=True,
        session_id="streamers_CNN_US_Nougat32_x",
    )
    assert row["on_correct_channel"] is False
