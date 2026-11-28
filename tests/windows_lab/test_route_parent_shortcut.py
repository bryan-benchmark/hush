"""section_route shortcuts must stamp route.parent — never hardcode sports."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.streamers_nav import (  # noqa: E402
    _norm_parent_label,
    flag_bad_shortcuts,
    kind_for_route_feed,
    shortcut_meta_from_route,
)
from tools.windows_lab.streamers_open import (  # noqa: E402
    parent_group_for_shortcut,
    save_shortcuts,
)


def test_kind_for_route_feed_news_vs_sports():
    assert kind_for_route_feed("national_news") == "news_linear"
    assert kind_for_route_feed("national_linear") == "sports_linear"
    assert kind_for_route_feed("national_entertainment") == "entertainment_linear"


def test_shortcut_meta_from_route_uses_parent():
    meta = shortcut_meta_from_route(
        {"parent": "US NEWS", "feed": "national_news", "child": "US: CNN"}
    )
    assert meta["group"] == "US NEWS"
    assert meta["kind"] == "news_linear"
    sports = shortcut_meta_from_route({"parent": "US SPORTS", "feed": "national_linear"})
    assert sports["group"] == "US SPORTS"
    assert sports["kind"] == "sports_linear"


def test_flag_bad_repairs_poisoned_cnn(tmp_path: Path):
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    # Minimal routes file with CNN_US parent US NEWS.
    routes = {
        "routes": {
            "CNN_US": {
                "id": "CNN_US",
                "parent": "US NEWS",
                "feed": "national_news",
                "child": "US: CNN",
            },
            "ESPN_US": {
                "id": "ESPN_US",
                "parent": "US SPORTS",
                "feed": "national_linear",
                "child": "US: ESPN",
            },
        }
    }
    (root / "indexes" / "streamers_nav_routes.json").write_text(
        json.dumps(routes), encoding="utf-8"
    )
    save_shortcuts(
        {
            "shortcuts": {
                "CNN_US": {
                    "id": "CNN_US",
                    "group": "US SPORTS SECTION",
                    "kind": "sports_linear",
                    "channel_title": "US: CNN",
                    "open": {
                        "method": "section_route",
                        "route_id": "CNN_US",
                    },
                },
                "ESPN_US": {
                    "id": "ESPN_US",
                    "group": "US SPORTS",
                    "kind": "sports_linear",
                    "channel_title": "US: ESPN",
                    "open": {
                        "method": "section_route",
                        "route_id": "ESPN_US",
                        "section": "US SPORTS",
                    },
                },
            }
        },
        root,
    )
    out = flag_bad_shortcuts(root)
    assert out["ok"] is True
    assert any(r["id"] == "CNN_US" for r in out["repaired"])
    cnn = json.loads((root / "indexes" / "streamers_open_shortcuts.json").read_text(encoding="utf-8"))
    row = cnn["shortcuts"]["CNN_US"]
    assert _norm_parent_label(row["group"]) == "US NEWS"
    assert row["kind"] == "news_linear"
    assert row["open"]["section"] == "US NEWS"
    assert parent_group_for_shortcut("CNN_US", row, root) == "US NEWS"
