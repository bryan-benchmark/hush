"""Parent-section list age. The rail walk itself stays on the television."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.windows_lab.guide_catalog import (
    _backs_for_parent_read,
    _rail_labels,
    groups_path,
    groups_stale,
    parent_column_open,
)


def test_missing_list_is_stale(tmp_path: Path) -> None:
    assert groups_stale(tmp_path) is True


def test_day_old_list_is_stale_and_a_fresh_one_is_not(tmp_path: Path) -> None:
    path = groups_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    path.write_text(
        json.dumps(
            {
                "collected_utc": (now - timedelta(hours=25)).isoformat(),
                "groups": ["AMAZON SPORTS"],
            }
        ),
        encoding="utf-8",
    )
    assert groups_stale(tmp_path, now=now) is True
    path.write_text(
        json.dumps(
            {
                "collected_utc": (now - timedelta(hours=2)).isoformat(),
                "groups": ["AMAZON SPORTS"],
            }
        ),
        encoding="utf-8",
    )
    assert groups_stale(tmp_path, now=now) is False


def test_rail_labels_ignore_the_grid() -> None:
    ui = ET.fromstring(
        """<hierarchy>
          <node text="AMAZON SPORTS" bounds="[40,200][400,260]"/>
          <node text="Broncos at Steelers" bounds="[700,200][1400,260]"/>
          <node text="US ABC SECTION" bounds="[40,280][480,340]"/>
          <node text="AK | ANCHORAGE | NBC - KTUU" bounds="[179,407][441,439]"/>
          <node text="Sat, Nov 28, 10:38 AM" bounds="[27,340][254,387]"/>
          <node text="Search" bounds="[40,40][200,80]"/>
        </hierarchy>"""
    )
    assert _rail_labels(ui) == ["AMAZON SPORTS", "US ABC SECTION"]


def test_fullscreen_takes_two_backs_and_a_station_list_takes_one() -> None:
    assert _backs_for_parent_read(place="dump_dead", dump_ok=False, labels=[]) == 2
    assert _backs_for_parent_read(place="section_grid", dump_ok=True, labels=[]) == 1
    assert _backs_for_parent_read(place="player", dump_ok=True, labels=[]) == 1
    assert (
        _backs_for_parent_read(
            place="section_grid",
            dump_ok=True,
            labels=["US SPORTS", "US NEWS", "US NBC SECTION"],
        )
        == 0
    )


def test_corner_header_is_not_the_parent_column() -> None:
    ui = ET.fromstring(
        """<hierarchy>
          <node text="US NBC SECTION" bounds="[995,86][1560,118]"/>
          <node text="AK | ANCHORAGE | NBC - KTUU" bounds="[179,407][441,439]"/>
          <node text="Sat, Nov 28, 10:38 AM" bounds="[27,340][254,387]"/>
        </hierarchy>"""
    )
    assert parent_column_open(ui) is False
    assert _rail_labels(ui) == []
