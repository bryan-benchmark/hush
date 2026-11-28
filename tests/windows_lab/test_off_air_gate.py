"""Off-air slate gate: refuse orphan ON_AIR and EPG placeholder pictures."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from tools.windows_lab.off_air_gate import (
    frame_looks_off_air,
    gate_start_on_air_record,
    recent_open_ok,
    record_open_receipt,
    texts_look_off_air,
)


def test_texts_detect_check_epg() -> None:
    hit = texts_look_off_air(["NFL", "CHECK EPG FOR NEXT SCHEDULED EVENT"])
    assert hit["off_air"] is True
    assert hit["matched"] == "check epg"


def test_texts_detect_stream_offline() -> None:
    hit = texts_look_off_air(["ESPN", "STREAM OFFLINE", "NO SCHEDULED EVENT"])
    assert hit["off_air"] is True
    assert hit["matched"] in {"stream offline", "no scheduled event"}


def test_frame_yellow_event_slate(tmp_path: Path) -> None:
    """STREAM OFFLINE look: near-black + thin yellow center copy."""
    im = Image.new("RGB", (640, 360), (12, 12, 14))
    d = ImageDraw.Draw(im)
    # Center gold "STREAM OFFLINE" stand-in
    d.rectangle((180, 160, 460, 175), fill=(220, 190, 60))
    d.rectangle((200, 185, 440, 195), fill=(210, 180, 55))
    path = tmp_path / "stream_offline.png"
    im.save(path)
    out = frame_looks_off_air(path)
    assert out["ok"] is True
    assert out["off_air"] is True
    assert out["method"] in {"yellow_event_slate", "near_black_slate"}


def test_texts_on_air_news() -> None:
    hit = texts_look_off_air(["CNN", "LIVE", "Breaking News"])
    assert hit["off_air"] is False


def _slate_png(path: Path) -> Path:
    """Dark slate + bright bottom caption band (CHECK EPG stand-in)."""
    im = Image.new("RGB", (640, 360), (25, 25, 28))
    d = ImageDraw.Draw(im)
    # Center logo glow
    d.ellipse((270, 110, 370, 210), fill=(80, 80, 90))
    # Bright caption line near bottom
    d.rectangle((80, 310, 560, 330), fill=(220, 220, 220))
    im.save(path)
    return path


def test_frame_caption_band_detects_slate(tmp_path: Path) -> None:
    p = _slate_png(tmp_path / "slate.png")
    out = frame_looks_off_air(p)
    assert out["ok"] is True
    assert out["off_air"] is True


def test_frame_live_looking_not_off_air(tmp_path: Path) -> None:
    im = Image.new("RGB", (640, 360), (40, 120, 200))
    d = ImageDraw.Draw(im)
    for i in range(0, 640, 40):
        d.rectangle((i, 0, i + 20, 360), fill=(200, 30, 30))
    path = tmp_path / "live.png"
    im.save(path)
    out = frame_looks_off_air(path)
    assert out["ok"] is True
    assert out["off_air"] is False


def test_open_receipt_required_for_espn(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("OHUSH_DATA_ROOT", str(tmp_path))
    (tmp_path / "indexes").mkdir(parents=True)
    # No receipt → refuse named linear without probing (probe mocked off).
    out = gate_start_on_air_record(
        "player 0",
        "ESPN_US",
        root=tmp_path,
        require_open_receipt=True,
        probe=False,
    )
    assert out["ok"] is False
    assert out["error"] == "open_receipt_missing"

    record_open_receipt(
        "player 0",
        channel_id="ESPN_US",
        ok=True,
        place="nav",
        root=tmp_path,
    )
    rec = recent_open_ok("player 0", "ESPN_US", root=tmp_path)
    assert rec["ok"] is True
    out2 = gate_start_on_air_record(
        "player 0",
        "ESPN_US",
        root=tmp_path,
        require_open_receipt=True,
        probe=False,
    )
    assert out2["ok"] is True


def test_off_air_strikes_do_not_preempt_on_first_hit(
    tmp_path: Path, monkeypatch
) -> None:
    from tools.windows_lab import off_air_gate

    monkeypatch.setenv("OHUSH_DATA_ROOT", str(tmp_path))
    (tmp_path / "indexes").mkdir(parents=True)
    sid = "streamers_cfb_Nougat32"
    stills = tmp_path / "authorized_sources" / sid / "stills"
    stills.mkdir(parents=True)
    for i in range(3):
        _slate_png(stills / f"still_{i:03d}.png")

    monkeypatch.setattr(
        "tools.windows_lab.instances.list_instances",
        lambda root=None: [{"id": "Nougat32", "source_kind": "streamers", "enabled": True}],
    )
    monkeypatch.setattr(
        "tools.windows_lab.locks.get_lock",
        lambda *a, **k: {"session_id": sid},
    )
    monkeypatch.setattr(
        "tools.windows_lab.frame_watch.freeze_score",
        lambda a, b: {"frozen": True, "ok": True},
    )
    preempted: list[str] = []

    def fake_preempt(iid, **k):
        preempted.append(iid)
        return {"ok": True, "instance_id": iid}

    monkeypatch.setattr("tools.windows_lab.farm_ops.preempt_on_air", fake_preempt)
    monkeypatch.setattr(off_air_gate, "_emit", lambda *a, **k: None)
    monkeypatch.setattr(off_air_gate, "ensure_data_layout", lambda root=None: tmp_path)

    # First two ticks: issue logged, no preempt.
    for _ in range(2):
        out = off_air_gate.check_locks_off_air(root=tmp_path, preempt=True, strikes_to_preempt=3)
        assert out["issues"]
        assert out["actions"][0].get("skipped") is True
        assert not preempted

    # Third strike preempts.
    out3 = off_air_gate.check_locks_off_air(root=tmp_path, preempt=True, strikes_to_preempt=3)
    assert preempted == ["Nougat32"]
    assert out3["actions"][0].get("skipped") is not True
