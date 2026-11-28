"""Corrupt screenrecord MP4 must fall back to screencap (not burn more segs)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.windows_lab.visual_archive import _distill_is_corrupt, record_stills_adb


def test_distill_corrupt_detection() -> None:
    assert _distill_is_corrupt("moov atom not found\nError opening input") is True
    assert _distill_is_corrupt("Invalid data found when processing input") is True
    assert _distill_is_corrupt("some other ffmpeg error") is False


def test_record_stills_adb_falls_back_on_moov(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OHUSH_STILLS_MODE", raising=False)

    calls = {"screenrecord": 0, "screencap": 0}

    def fake_connect(instance):
        return True, "ok"

    def fake_adb(instance, args, timeout=10):
        cmd = " ".join(str(a) for a in args)
        if "screenrecord" in cmd:
            calls["screenrecord"] += 1
            return 0, "OK"
        if "pull" in cmd:
            # Pretend pull wrote a fat but corrupt mp4.
            dest = Path(str(args[-1]))
            dest.write_bytes(b"\x00" * 2000)
            return 0, "pulled"
        return 0, ""

    def fake_adb_bytes(instance, args, timeout=10):
        calls["screencap"] += 1
        # Minimal fake PNG
        return 0, b"\x89PNG\r\n\x1a\n" + b"\x00" * 120, ""

    def fake_distill(*_a, **_k):
        return {
            "ok": False,
            "still_count": 0,
            "error": "[mov] moov atom not found\nError opening input file",
        }

    monkeypatch.setattr("tools.windows_lab.instances.connect_adb", fake_connect)
    monkeypatch.setattr("tools.windows_lab.instances.adb", fake_adb)
    monkeypatch.setattr("tools.windows_lab.instances.adb_bytes", fake_adb_bytes)
    monkeypatch.setattr(
        "tools.windows_lab.visual_archive.distill_video_to_stills",
        fake_distill,
    )

    out = record_stills_adb(
        instance={"id": "Nougat32", "adb_serial": "127.0.0.1:5555"},
        seconds=3.0,
        session_dir=tmp_path,
        interval_sec=1.0,
        t0_sec=0.0,
        chunk_index=0,
    )
    assert out["ok"] is True
    assert out["mode"] == "screencap"
    assert out["still_count"] >= 1
    assert calls["screenrecord"] == 1  # one failed seg, then stop
    assert calls["screencap"] >= 1
    assert any(s.get("corrupt_mp4") or s.get("fallback") == "screencap" for s in out["segments"])


def test_stills_mode_screencap_skips_screenrecord(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OHUSH_STILLS_MODE", "screencap")
    calls = {"screenrecord": 0, "screencap": 0}

    def fake_connect(instance):
        return True, "ok"

    def fake_adb(instance, args, timeout=10):
        if "screenrecord" in " ".join(str(a) for a in args):
            calls["screenrecord"] += 1
        return 0, ""

    def fake_adb_bytes(instance, args, timeout=10):
        calls["screencap"] += 1
        return 0, b"\x89PNG\r\n\x1a\n" + b"\x00" * 120, ""

    monkeypatch.setattr("tools.windows_lab.instances.connect_adb", fake_connect)
    monkeypatch.setattr("tools.windows_lab.instances.adb", fake_adb)
    monkeypatch.setattr("tools.windows_lab.instances.adb_bytes", fake_adb_bytes)

    out = record_stills_adb(
        instance={"id": "Nougat32"},
        seconds=2.5,
        session_dir=tmp_path,
        interval_sec=1.0,
    )
    assert out["ok"] is True
    assert out["mode"] == "screencap"
    assert calls["screenrecord"] == 0
    assert calls["screencap"] >= 1
