"""You-mark apply must not rewrite key.jsonl every overnight batch."""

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


def _seed(root: Path) -> None:
    from tools.windows_lab.coverage_farm import farm_label_dir

    label = farm_label_dir(root)
    audit = label / "audit"
    audit.mkdir(parents=True, exist_ok=True)
    (label / "key.jsonl").write_text(
        json.dumps(
            {
                "clip": "sess_a_0_5",
                "session": "sess_a",
                "t0": 0.0,
                "t1": 5.0,
                "bucket": "program",
                "channel": "ESPN_US",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (audit / "EPISODE_HUMAN_FRAMES.json").write_text(
        json.dumps(
            {
                "sessions": {"sess_a": {"10": "mute", "11": "mute"}},
                "cuts": {},
                "done": {},
            }
        )
        + "\n",
        encoding="utf-8",
    )


def test_second_apply_skips_and_rotates_backups(data_root: Path) -> None:
    from tools.windows_lab import farm_apply_you_marks as ym
    from tools.windows_lab.coverage_farm import farm_label_dir

    _seed(data_root)
    label = farm_label_dir(data_root)
    first = ym.apply(dry_run=False)
    assert first.get("ok") is True
    assert not first.get("skipped")
    assert Path(first["backup"]).is_file()

    # Flood of identical backups from a thrash night.
    for i in range(8):
        p = label / f"key.jsonl.bak_you_flood_{i:02d}"
        p.write_text("old\n", encoding="utf-8")

    second = ym.apply(dry_run=False)
    assert second.get("ok") is True
    assert second.get("skipped") is True
    assert second.get("reason") == "marks_unchanged"
    assert second.get("bak_you_removed", 0) >= 3
    left = list(label.glob("key.jsonl.bak_you_*"))
    assert len(left) <= ym.BAK_YOU_KEEP
