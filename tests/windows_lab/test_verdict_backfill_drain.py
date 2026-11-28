"""Overnight/backfill must walk the session queue — never re-pick one head take."""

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


def _prep_session(root: Path, name: str, *, help_n: int = 0) -> None:
    from tools.windows_lab.coverage_farm import farm_label_dir, streamers_capture_root

    cap = streamers_capture_root(root) / name
    cap.mkdir(parents=True, exist_ok=True)
    (cap / "audio.wav").write_bytes(b"RIFF")
    audit = farm_label_dir(root) / "audit" / name
    audit.mkdir(parents=True, exist_ok=True)
    (audit / "hops.jsonl").write_text("{}\n", encoding="utf-8")
    (audit / "hops_acoustic.jsonl").write_text("{}\n", encoding="utf-8")
    (audit / "hops_vision.jsonl").write_text(
        json.dumps({"channels": {"vision": {"ok": True, "visual": {"ok": True}}}}) + "\n",
        encoding="utf-8",
    )
    if help_n <= 0:
        return
    key = farm_label_dir(root) / "key.jsonl"
    rows = []
    if key.is_file():
        for line in key.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    for i in range(help_n):
        rows.append(
            {
                "clip": f"{name}_help_{i}",
                "session": name,
                "t0": float(i),
                "t1": float(i) + 1.0,
                "ask": "review",
                "bucket": "program",
            }
        )
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def test_drain_queue_prefers_help_over_idle_ready(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import farm_multichannel_pass as mp

    _prep_session(data_root, "20261114T0000Z_fox_local", help_n=0)
    _prep_session(data_root, "20261120T1200Z_espn_us", help_n=5)
    _prep_session(data_root, "20261121T0100Z_abc_local", help_n=2)

    monkeypatch.setattr(
        mp,
        "prepared_sessions",
        lambda root=None: [
            "20261114T0000Z_fox_local",
            "20261120T1200Z_espn_us",
            "20261121T0100Z_abc_local",
        ],
    )
    monkeypatch.setattr(mp, "_needs_vision", lambda s, hop_s=5.0: False)

    q = mp.drain_session_queue(include_idle_ready=False)
    assert q[0] == "20261120T1200Z_espn_us"
    assert "20261114T0000Z_fox_local" not in q

    q2 = mp.drain_session_queue(include_idle_ready=True)
    assert q2[-1] == "20261114T0000Z_fox_local"


def test_run_batches_walks_queue_not_same_head(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import farm_verdict_backfill as vb

    seen: list[list[str]] = []

    def fake_multi(**kwargs):
        chunk = list(kwargs.get("sessions") or [])
        seen.append(chunk)
        return {
            "sessions": chunk,
            "consensus_locked_total": 0,
            "disagree_hops_total": 0,
            "triage_episodes": 0,
            "receipt": None,
        }

    beats: list[dict] = []

    monkeypatch.setattr(vb, "multichannel_run", fake_multi)
    monkeypatch.setattr(vb, "acquire_label_lock", lambda **k: {"ok": True})
    monkeypatch.setattr(vb, "release_label_lock", lambda **k: {"ok": True})
    monkeypatch.setattr(vb, "label_lock_status", lambda: {"held": False})
    monkeypatch.setattr(vb, "_ollama_ok", lambda: {"ok": True})
    monkeypatch.setattr(vb, "_help_asks", lambda: 10)
    monkeypatch.setattr(vb, "append_verdict_tick", lambda tick: None)
    monkeypatch.setattr(
        vb,
        "label_heartbeat",
        lambda **fields: beats.append(fields) or {"ok": True},
    )
    monkeypatch.setattr(
        vb,
        "_prepare_unprepared",
        lambda **k: {"ok": True, "prepared_n": 0, "sessions": []},
    )
    monkeypatch.setattr(
        vb,
        "write_overnight_board",
        lambda: {"day_et": "2026-11-25", "help_asks_now": 10, "coverage": {}},
    )
    monkeypatch.setattr(
        vb,
        "drain_session_queue",
        lambda exclude=None, include_idle_ready=False: [
            "sess_a",
            "sess_b",
            "sess_c",
        ]
        if not exclude
        else [],
    )

    out = vb.run_batches(batch=1, max_batches=3, sleep_s=0, trigger="test")
    assert out["batches"] == 3
    assert seen == [["sess_a"], ["sess_b"], ["sess_c"]]
    assert out["processed_n"] == 3
    assert "sess_a" in out["processed_sessions"]
    assert any(b.get("phase") == "boot" for b in beats)
    assert sum(1 for b in beats if b.get("phase") == "batch") == 3


def test_run_batches_does_not_stop_on_missing_hops(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: missing_hops==0 used to abort after the first batch."""
    from tools.windows_lab import farm_verdict_backfill as vb

    calls = {"n": 0}

    def fake_multi(**kwargs):
        calls["n"] += 1
        return {
            "sessions": list(kwargs.get("sessions") or []),
            "consensus_locked_total": 1,
            "disagree_hops_total": 0,
            "triage_episodes": 0,
            "receipt": None,
        }

    monkeypatch.setattr(vb, "multichannel_run", fake_multi)
    monkeypatch.setattr(vb, "acquire_label_lock", lambda **k: {"ok": True})
    monkeypatch.setattr(vb, "release_label_lock", lambda **k: {"ok": True})
    monkeypatch.setattr(vb, "label_lock_status", lambda: {"held": False})
    monkeypatch.setattr(vb, "_ollama_ok", lambda: {"ok": True})
    monkeypatch.setattr(vb, "_help_asks", lambda: 100)
    monkeypatch.setattr(vb, "append_verdict_tick", lambda tick: None)
    monkeypatch.setattr(vb, "label_heartbeat", lambda **fields: {"ok": True})
    monkeypatch.setattr(
        vb,
        "_prepare_unprepared",
        lambda **k: {"ok": True, "prepared_n": 0, "sessions": []},
    )
    monkeypatch.setattr(
        vb,
        "write_overnight_board",
        lambda: {"day_et": "2026-11-25", "help_asks_now": 99, "coverage": {"missing_hops": 0}},
    )
    monkeypatch.setattr(
        vb,
        "drain_session_queue",
        lambda exclude=None, include_idle_ready=False: ["a", "b"] if not exclude else [],
    )

    out = vb.run_batches(batch=1, max_batches=2, sleep_s=0, trigger="overnight")
    assert calls["n"] == 2
    assert out["stop_why"] == "max_batches"
