import wave
from pathlib import Path

from tools.windows_lab.verdict_cloud import episode_id, pending_episodes, safe_id, schedule_view, _slice_wav


def test_pending_skips_done_and_stops_at_the_limit():
    triage = {
        "sessions": [
            {
                "session": "streamers_a",
                "channel": "ESPN",
                "episodes": [
                    {"t0": 10, "t1": 20, "action": {"do": "human_review"}, "why": "disagree", "story": [{"visual": "booth"}]},
                    {"t0": 30, "t1": 40, "action": {"do": "auto"}},
                    {"t0": 50, "t1": 55, "action": {"do": "human_review"}},
                ],
            }
        ]
    }
    done = {episode_id("streamers_a", 10, 20): {"session": "streamers_a"}}
    rows = pending_episodes(triage, done, limit=5)
    assert [row["id"] for row in rows] == [episode_id("streamers_a", 50, 55)]
    assert rows[0]["channel"] == "ESPN"
    assert safe_id(rows[0]["id"]).startswith("streamers_a_")


def test_schedule_view_is_a_read_only_grid():
    board = {
        "built_utc": "2026-12-01T18:00:00Z",
        "timeline": [
            {"day_short": "Tue 1", "time_range": "1:00p–2:00p", "label_a": "CBS", "label_b": "ABC", "is_now": True, "duration_label": "1h"},
            {"day_short": "Tue 1", "time_range": "2:00p–3:00p", "stream_a": "ESPN_US", "stream_b": "FS1", "is_now": False},
        ],
    }
    view = schedule_view(board)
    assert view["now"]["player_1"] == "CBS"
    assert view["rows"][1]["player_1"] == "ESPN_US"
    assert "catalog" not in view


def test_slice_wav_caps_a_long_stretch(tmp_path: Path):
    src = tmp_path / "audio.wav"
    with wave.open(str(src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 8000 * 40)
    dest = tmp_path / "clip.wav"
    heard = _slice_wav(src, dest, 0, 90)
    assert dest.is_file()
    assert heard == 30.0
