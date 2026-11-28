"""One correct open path per linear — identity DB, not search."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.open_identity import (  # noqa: E402
    apply_identity_to_job,
    resolve_open_identity,
    search_forbidden,
    sync_open_identity,
)


def _seed(root: Path) -> None:
    indexes = root / "indexes"
    indexes.mkdir(parents=True)
    (indexes / "streamers_tv_groups.json").write_text(
        json.dumps(
            {
                "groups": [
                    "US SPORTS",
                    "US NEWS",
                    "US ENTERTAINMENT",
                    "ESPN+ SECTION",
                    "MAX SPORTS",
                ]
            }
        ),
        encoding="utf-8",
    )
    (indexes / "streamers_nav_routes.json").write_text(
        json.dumps(
            {
                "routes": {
                    "ESPN_US": {
                        "id": "ESPN_US",
                        "parent": "US SPORTS",
                        "child": "US: ESPN",
                        "feed": "national_linear",
                        "why": "Parent US SPORTS → US: ESPN",
                        "reject_groups": ["ESPN+ SECTION", "MAX SPORTS"],
                    },
                    "ESPN2_US": {
                        "id": "ESPN2_US",
                        "parent": "US SPORTS",
                        "child": "US: ESPN 2",
                        "feed": "national_linear",
                        "why": "Parent US SPORTS → US: ESPN 2",
                    },
                    "FOX_NEWS_US": {
                        "id": "FOX_NEWS_US",
                        "parent": "US NEWS",
                        "child": "US: FOX NEWS",
                        "feed": "national_news",
                    },
                    "ESPN_MAX_BAD": {
                        "id": "ESPN_MAX_BAD",
                        "goal": "national_linear_trap",
                        "parent": "MAX SPORTS",
                        "child": "(MAX SPORTS) ESPN",
                    },
                }
            }
        ),
        encoding="utf-8",
    )


def test_sync_and_resolve_espn_aliases(tmp_path: Path):
    _seed(tmp_path)
    out = sync_open_identity(tmp_path)
    assert out["ok"]
    assert out["targets"] >= 3
    assert out["aliases"] >= 5

    for token in ("ESPN_US", "ESPN", "US: ESPN", "MNF_ESPN"):
        ident = resolve_open_identity(token, root=tmp_path)
        assert ident is not None, token
        assert ident["route_id"] == "ESPN_US"
        assert ident["parent"] == "US SPORTS"
        assert ident["child"] == "US: ESPN"
        assert ident["ban_search"] is True
        assert ident["open_via"] == "nav"
        assert search_forbidden(token, root=tmp_path)

    fox = resolve_open_identity("FOX NEWS", root=tmp_path)
    assert fox and fox["route_id"] == "FOX_NEWS_US"
    assert fox["parent"] == "US NEWS"


def test_null_nav_route_job_stamps_espn(tmp_path: Path):
    _seed(tmp_path)
    sync_open_identity(tmp_path)
    job = apply_identity_to_job(
        {"channel_id": "ESPN", "shortcut_id": None, "nav_route": None},
        root=tmp_path,
    )
    assert job["nav_route"] == "ESPN_US"
    assert job["open_via"] == "nav"
    assert job["open_identity"]["parent"] == "US SPORTS"


def test_bad_trap_route_not_a_target(tmp_path: Path):
    _seed(tmp_path)
    sync_open_identity(tmp_path)
    assert resolve_open_identity("ESPN_MAX_BAD", root=tmp_path) is None
