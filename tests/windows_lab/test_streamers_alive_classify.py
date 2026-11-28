"""Sports chrome must not trip error_ui from bare TIMEOUT / 522."""

from __future__ import annotations

from tools.windows_lab.streamers_alive import classify_alive_texts


def test_cfb_scorebug_timeout_not_down() -> None:
    out = classify_alive_texts(
        ["COLLEGE FOOTBALL", "ARKANSAS", "TIMEOUT", "522", "ESPN"],
        dark_ratio=0.2,
        picture_verdict="likely_playing",
    )
    assert out["down"] is False
    assert out["sports_chrome"] is True
    assert out["soft_hits"]
    assert "sports_chrome_soft" in str(out["reason"])


def test_bare_522_needs_dark_error_panel() -> None:
    soft = classify_alive_texts(
        ["522", "Retry"],
        dark_ratio=0.3,
        picture_verdict="uncertain",
    )
    assert soft["down"] is False

    hard = classify_alive_texts(
        ["522", "Retry"],
        dark_ratio=0.9,
        picture_verdict="cloud_network_error",
    )
    assert hard["down"] is True
    assert "error_ui" in str(hard["reason"])


def test_hard_cloudflare_still_down() -> None:
    out = classify_alive_texts(
        ["Cloudflare", "Error code 522", "Unable to connect"],
        dark_ratio=0.95,
        picture_verdict="cloud_network_error",
    )
    assert out["down"] is True
    assert out["hits"]
