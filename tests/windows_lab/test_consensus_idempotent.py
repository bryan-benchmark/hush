"""Consensus must not re-stamp the same synthetic lock every overnight tick."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.config import ensure_data_layout


@pytest.fixture()
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "OHushData"
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(root))
    ensure_data_layout(root)
    return root


def test_synthetic_lock_not_reapplied(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import farm_consensus as fc
    from tools.windows_lab.coverage_farm import farm_label_dir, streamers_capture_root

    session = "20261114T0000Z_fox_local"
    cap = streamers_capture_root(data_root) / session
    cap.mkdir(parents=True, exist_ok=True)
    label = farm_label_dir(data_root)
    audit = label / "audit" / session
    audit.mkdir(parents=True, exist_ok=True)
    # One agree hop covering 3950-4010.
    (audit / "hops.jsonl").write_text(
        json.dumps(
            {
                "t0": 3950.0,
                "t1": 4010.0,
                "disagreement": False,
                "channels": {
                    "acoustic": {"label": "play"},
                    "vision": {"label": "play"},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (label / "key.jsonl").write_text("", encoding="utf-8")

    monkeypatch.setattr(
        fc,
        "consensus_ranges_for_session",
        lambda session, root=None: {
            "ranges": [
                {
                    "t0": 3950.0,
                    "t1": 4010.0,
                    "label": "play",
                    "why": "agree:acoustic=play,vision=play",
                }
            ],
            "n_hops": 1,
            "n_agree_hops": 1,
            "n_disagree_hops": 0,
            "n_skip_hops": 0,
        },
    )

    first = fc.apply_consensus_locks(session, root=data_root)
    assert first["locked_n"] == 1
    second = fc.apply_consensus_locks(session, root=data_root)
    assert second["locked_n"] == 0
    assert int(second.get("skipped_already_locked") or 0) >= 1
