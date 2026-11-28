"""ESPN2 in the guide is the row ``US: ESPN 2``."""

from tools.windows_lab.streamers_nav import score_row


def test_espn2_guide_row_wins() -> None:
    score = score_row("US: ESPN 2", match="ESPN2", prefer=["ESPN2"], reject=[])
    assert score >= 10
    assert score > score_row("US: ESPN", match="ESPN2", prefer=["ESPN2"], reject=[])


def test_espn2_siblings_stay_rejected() -> None:
    for title in ("US: ESPN DEPORTES", "US: ESPN U", "US: ESPNEWS", "US: ESPN 8 THE OCHO"):
        assert score_row(title, match="ESPN2", prefer=["ESPN2"], reject=[]) < 0


def test_espn_target_still_rejects_espn2() -> None:
    assert score_row("US: ESPN 2", match="ESPN", prefer=["US: ESPN"], reject=[]) < 0
    assert score_row("US: ESPN", match="ESPN", prefer=["US: ESPN"], reject=[]) >= 10
