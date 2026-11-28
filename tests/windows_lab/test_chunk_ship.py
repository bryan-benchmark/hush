"""Mid-take chunk ship: sealed WAV → GCS (mocked)."""

from __future__ import annotations

import json
from pathlib import Path

from tools.windows_lab import chunk_ship


def _wav(path: Path, nbytes: int = 80_000) -> Path:
    path.write_bytes(b"RIFF" + b"\x00" * (nbytes - 4))
    return path


def test_pending_and_ship_marks_verified(monkeypatch, tmp_path: Path) -> None:
    sess = tmp_path / "authorized_sources" / "streamers_test_ESPN"
    sess.mkdir(parents=True)
    _wav(sess / "audio_0000.wav")
    _wav(sess / "audio_0001.wav")

    monkeypatch.setattr(chunk_ship, "sha256_file", lambda p: "abc")

    calls: list[list[str]] = []
    verified_after_cp: set[str] = set()

    def fake_verified(dest, digest, size):
        return dest in verified_after_cp

    def fake_gcloud(args, timeout=600.0):
        calls.append(list(args))
        if "cp" in args:
            # dest is last path-like gs:// arg
            for a in args:
                if str(a).startswith("gs://"):
                    verified_after_cp.add(str(a))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        return R()

    monkeypatch.setattr(chunk_ship, "already_verified", fake_verified)
    monkeypatch.setattr(chunk_ship, "_run_gcloud", fake_gcloud)

    assert chunk_ship.pending_wavs(sess) == ["audio_0000.wav", "audio_0001.wav"]
    out = chunk_ship.ship_wav(sess, "audio_0000.wav", background=False)
    assert out.get("ok") is True
    assert out.get("cloud_verified") is True
    assert "storage" in calls[0] and "cp" in calls[0]
    assert chunk_ship.pending_wavs(sess) == ["audio_0001.wav"]
    state = json.loads((sess / "chunk_ship_state.json").read_text(encoding="utf-8"))
    assert state["shipped"]["audio_0000.wav"]["cloud_verified"] is True


def test_schedule_chunk_ship_never_raises(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        chunk_ship,
        "ship_wav",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    out = chunk_ship.schedule_chunk_ship(tmp_path, "audio_0000.wav")
    assert out.get("ok") is False


def test_disk_pressure_pages(monkeypatch, tmp_path: Path) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        chunk_ship,
        "_notify",
        lambda event, **k: sent.append(event),
    )
    monkeypatch.setattr(chunk_ship, "_emit", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.windows_lab.config.ensure_data_layout", lambda root=None: tmp_path
    )

    class U:
        free = 5 * (1024**3)
        total = 100 * (1024**3)

    monkeypatch.setattr("shutil.disk_usage", lambda p: U)
    out = chunk_ship.check_disk_pressure(root=tmp_path, min_free_gb=40)
    assert out["ok"] is False
    assert "disk_pressure" in sent
