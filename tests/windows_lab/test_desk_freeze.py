"""Desk freeze gate: 0% tick-to-tick change arms recover after HUSH_FRAME_FREEZE_S."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from tools.windows_lab.desk_freeze import compare_to_prev
from tools.windows_lab.frame_watch import _freeze_score_hash, freeze_score


def _solid(path: Path, color: tuple[int, int, int] = (40, 40, 40)) -> Path:
    Image.new("RGB", (64, 36), color).save(path)
    return path


def test_freeze_score_pil_detects_identical(tmp_path: Path) -> None:
    a = _solid(tmp_path / "a.png", (10, 20, 30))
    b = _solid(tmp_path / "b.png", (10, 20, 30))
    out = freeze_score(a, b)
    assert out["ok"] is True
    assert out["frozen"] is True
    assert out["mean_diff"] < 2.5


def test_freeze_score_pil_detects_motion(tmp_path: Path) -> None:
    a = _solid(tmp_path / "a.png", (10, 20, 30))
    b = _solid(tmp_path / "b.png", (200, 10, 10))
    out = freeze_score(a, b)
    assert out["ok"] is True
    assert out["frozen"] is False


def test_freeze_score_hash_fallback(tmp_path: Path) -> None:
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    a.write_bytes(b"same-bytes")
    b.write_bytes(b"same-bytes")
    same = _freeze_score_hash(a, b)
    assert same["frozen"] is True
    assert same["method"] == "sha256"
    b.write_bytes(b"other-bytes")
    diff = _freeze_score_hash(a, b)
    assert diff["frozen"] is False


def test_compare_to_prev_kicks_after_limit(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HUSH_FRAME_FREEZE_S", "60")
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    (root / "work").mkdir(parents=True)

    t0 = 1_000_000.0
    f1 = _solid(tmp_path / "f1.png", (5, 5, 5))
    base = compare_to_prev("player 1", f1, root=root, now_ts=t0)
    assert base["baseline"] is True
    assert base["needs_recover"] is False

    f2 = _solid(tmp_path / "f2.png", (5, 5, 5))
    # First identical minute: age ~60s → stuck immediately (0% vs prior tick).
    stuck = compare_to_prev("player 1", f2, root=root, now_ts=t0 + 60.0)
    assert stuck["frozen_now"] is True
    assert stuck["freeze_age_s"] >= 60.0
    assert stuck["needs_recover"] is True
    assert "picture_frozen" in str(stuck.get("stuck_reason") or "")

    f3 = _solid(tmp_path / "f3.png", (250, 10, 10))
    moving = compare_to_prev("player 1", f3, root=root, now_ts=t0 + 90.0)
    assert moving["frozen_now"] is False
    assert moving["needs_recover"] is False
    assert moving["freeze_age_s"] == 0.0


def test_flap_two_freeze_episodes_marks_sick(tmp_path: Path, monkeypatch) -> None:
    """Play→freeze→twitch→freeze within window → recover without waiting 60s twice."""
    monkeypatch.setenv("HUSH_FRAME_FREEZE_S", "60")
    monkeypatch.setenv("OHUSH_FREEZE_FLAP_EPISODES", "2")
    monkeypatch.setenv("OHUSH_FREEZE_FLAP_WINDOW_S", "600")
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    (root / "work").mkdir(parents=True)
    t0 = 2_000_000.0
    iid = "Nougat32"

    # Baseline
    compare_to_prev(iid, _solid(tmp_path / "a.png", (1, 1, 1)), root=root, now_ts=t0)
    # Freeze episode 1 (short — not aged)
    ep1 = compare_to_prev(
        iid, _solid(tmp_path / "b.png", (1, 1, 1)), root=root, now_ts=t0 + 10.0
    )
    assert ep1["frozen_now"] is True
    assert ep1["needs_recover"] is False
    # Brief motion (twitch — resets age, starts flap clock)
    twitch = compare_to_prev(
        iid, _solid(tmp_path / "c.png", (200, 20, 20)), root=root, now_ts=t0 + 20.0
    )
    assert twitch["frozen_now"] is False
    # Freeze episode 2 → flap sick
    ep2 = compare_to_prev(
        iid, _solid(tmp_path / "d.png", (200, 20, 20)), root=root, now_ts=t0 + 30.0
    )
    assert ep2["frozen_now"] is True
    assert ep2["sick"] is True
    assert ep2["needs_recover"] is True
    assert "freeze_flap" in str(ep2.get("stuck_reason") or "")


def test_motion_proof_required_after_clear(tmp_path: Path, monkeypatch) -> None:
    from tools.windows_lab.desk_freeze import clear_freeze_baseline

    monkeypatch.setenv("OHUSH_MOTION_STREAK_CLEAR", "3")
    root = tmp_path
    (root / "indexes").mkdir(parents=True)
    (root / "work").mkdir(parents=True)
    t0 = 3_000_000.0
    iid = "Nougat32"
    clear_freeze_baseline(iid, root=root)
    # First post-clear frame is baseline
    b = compare_to_prev(iid, _solid(tmp_path / "p0.png", (10, 10, 10)), root=root, now_ts=t0)
    assert b.get("baseline") is True
    # Three moving frames clear awaiting_motion_proof
    for i, color in enumerate([(40, 10, 10), (80, 10, 10), (120, 10, 10)], start=1):
        out = compare_to_prev(
            iid,
            _solid(tmp_path / f"p{i}.png", color),
            root=root,
            now_ts=t0 + i * 5.0,
        )
    assert out["motion_proof_needed"] is False
    assert out["sick"] is False
    assert out["needs_recover"] is False
