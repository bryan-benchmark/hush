"""Label board record: counts only, no local paths."""

from __future__ import annotations

import json
from pathlib import Path

from tools.windows_lab import lab_board


def test_board_document_is_the_pile() -> None:
    doc = lab_board.board_document(
        {
            "updated_utc": "2026-11-30T11:15:00Z",
            "day_et": "2026-11-30",
            "ticks_today": 15,
            "coverage": {
                "prepared_sessions": 525,
                "with_hops": 253,
                "missing_hops": 272,
            },
            "capacity": {"backlog_sessions": 284, "plain": "backlog 284"},
            "last_tick": {
                "utc": "2026-11-30T11:15:08Z",
                "mode": "drain_queue",
                "sessions_n": 2,
                "sessions": ["a", "b"],
                "receipt": r"C:\OHushData\secret.json",
            },
            "tick_log": r"C:\OHushData\indexes\farm_labels\audit\verdict_ticks.jsonl",
        },
        live_job={"phase": "vision", "session": "tape_1"},
    )
    assert doc["pile"] == {"prepared": 525, "done": 253, "waiting": 272}
    assert doc["last_tick"]["sessions"] == ["a", "b"]
    blob = json.dumps(doc)
    assert "OHushData" not in blob
    assert "receipt" not in blob
    assert doc["live_job"]["phase"] == "vision"


def test_publish_writes_lab_board_current(monkeypatch, tmp_path: Path) -> None:
    label = tmp_path / "indexes" / "farm_labels"
    label.mkdir(parents=True)
    (label / "overnight_verdict.json").write_text(
        json.dumps(
            {
                "updated_utc": "2026-11-30T11:15:00Z",
                "coverage": {"prepared_sessions": 10, "with_hops": 4, "missing_hops": 6},
            }
        ),
        encoding="utf-8",
    )
    written: dict = {}

    class Doc:
        def set(self, doc):
            written["doc"] = doc

    class Col:
        def document(self, name):
            written["id"] = name
            return Doc()

    class Db:
        def collection(self, name):
            written["col"] = name
            return Col()

    monkeypatch.setattr("tools.windows_lab.coverage_farm.farm_label_dir", lambda root=None: label)
    monkeypatch.setattr("tools.windows_lab.fleet_cloud.firestore_client", lambda root=None: Db())
    out = lab_board.publish_lab_board(tmp_path)
    assert out["ok"] is True
    assert written["col"] == "lab_board"
    assert written["id"] == "current"
    assert written["doc"]["pile"]["waiting"] == 6
