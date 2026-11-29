"""A dead player is booted from the seat. A live tape and the other player stay."""

from __future__ import annotations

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


def test_instance_token_does_not_match_the_other_player() -> None:
    from tools.windows_lab.engine_boot import command_is_instance

    p0 = "session start --instance Nougat32 --channel ON_AIR_CONTINUE"
    p1 = "session start --instance Nougat32_1 --channel ON_AIR_CONTINUE"
    assert command_is_instance(p0, "Nougat32")
    assert not command_is_instance(p1, "Nougat32")
    assert command_is_instance(p1, "Nougat32_1")
    assert not command_is_instance(p0, "Nougat32_1")


def test_window_match_is_exact() -> None:
    from tools.windows_lab.engine_boot import window_is_up

    titles = ["BlueStacks App Player 1"]
    assert window_is_up("BlueStacks App Player 1", titles)
    assert not window_is_up("BlueStacks App Player", titles)


def test_offline_serial_is_not_up() -> None:
    from tools.windows_lab.engine_boot import serial_is_up

    text = "List of devices attached\n127.0.0.1:5565\toffline\n127.0.0.1:5555\tdevice\n"
    assert serial_is_up("127.0.0.1:5555", text)
    assert not serial_is_up("127.0.0.1:5565", text)


def test_player0_window_does_not_count_as_player1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.windows_lab import engine_boot

    monkeypatch.setattr(
        engine_boot,
        "_adb_devices",
        lambda instance: (True, "127.0.0.1:5555\tdevice\n"),
    )
    monkeypatch.setattr(engine_boot, "_titles", lambda: ["BlueStacks App Player"])
    p1 = engine_boot.player_is_down(
        {
            "adb_serial": "127.0.0.1:5565",
            "window_title": "BlueStacks App Player 1",
        }
    )
    p0 = engine_boot.player_is_down(
        {
            "adb_serial": "127.0.0.1:5555",
            "window_title": "BlueStacks App Player",
        }
    )
    assert p1["down"] is True
    assert p0["down"] is False


def test_failed_probe_does_not_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import engine_boot

    monkeypatch.setattr(engine_boot, "_adb_devices", lambda instance: (False, "timeout"))
    monkeypatch.setattr(engine_boot, "_titles", lambda: None)
    probe = engine_boot.player_is_down(
        {"adb_serial": "127.0.0.1:5555", "window_title": "BlueStacks App Player"}
    )
    assert probe["down"] is False
    assert probe["why"] == "probe_failed"


def _holds(root: Path) -> None:
    from tools.windows_lab.schedule_walk import note_playback_hold

    note_playback_hold(
        "Nougat32",
        "ABC_LOCAL_FLAGSHIP",
        kind="fullscreen",
        chosen="WBMA",
        parent="US ABC SECTION",
        root=root,
    )
    note_playback_hold(
        "Nougat32_1",
        "NBC_LOCAL_FLAGSHIP",
        kind="fullscreen",
        chosen="WVTM",
        parent="US NBC SECTION",
        root=root,
    )


def _patch_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.windows_lab import instances

    monkeypatch.setattr(
        instances,
        "get_instance",
        lambda instance_id, root=None: {
            "id": instance_id,
            "engine": instance_id,
            "adb_serial": "127.0.0.1:5565",
            "window_title": "BlueStacks App Player 1",
        },
    )


def test_dead_player_drops_its_start_and_its_hold_only(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import engine_boot
    from tools.windows_lab.locks import acquire, get_lock
    from tools.windows_lab.schedule_walk import _load_holds

    _patch_instance(monkeypatch)
    _holds(data_root)
    acquire(
        "streamers",
        "Nougat32",
        session_id="streamers_live_Nougat32",
        holder_pid=None,
        root=data_root,
    )
    acquire(
        "streamers",
        "Nougat32_1",
        session_id="starting_onair_Nougat32_1_1",
        holder_pid=None,
        root=data_root,
    )
    monkeypatch.setattr(
        engine_boot, "player_is_down", lambda inst: {"down": True, "why": "window_and_adb_gone"}
    )
    monkeypatch.setattr(engine_boot, "_capture_pids", lambda instance_id: [])
    monkeypatch.setattr(engine_boot, "_running_engines", lambda: (True, ["Nougat32"]))
    stopped: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.instances.stop_bluestacks",
        lambda *a, **k: stopped.append(a[0]) or {"ok": True},
    )
    out = engine_boot.boot_dead_player("Nougat32_1", root=data_root)
    assert out["action"] == "boot"
    assert out["cleared_hold"] is True
    assert stopped == []
    assert get_lock("streamers", "Nougat32_1", data_root) is None
    assert get_lock("streamers", "Nougat32", data_root) is not None
    holds = _load_holds(data_root)
    assert "Nougat32_1" not in holds
    assert holds["Nougat32"]["channel_id"] == "ABC_LOCAL_FLAGSHIP"


def test_live_tape_is_not_booted(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import engine_boot
    from tools.windows_lab.locks import acquire, get_lock

    _patch_instance(monkeypatch)
    _holds(data_root)
    acquire(
        "streamers",
        "Nougat32_1",
        session_id="streamers_live_Nougat32_1",
        holder_pid=None,
        root=data_root,
    )
    monkeypatch.setattr(
        engine_boot, "player_is_down", lambda inst: {"down": True, "why": "window_and_adb_gone"}
    )
    out = engine_boot.boot_dead_player("Nougat32_1", root=data_root)
    assert out["action"] == "leave_tape"
    assert get_lock("streamers", "Nougat32_1", data_root) is not None
    from tools.windows_lab.schedule_walk import _load_holds

    assert "Nougat32_1" in _load_holds(data_root)


def test_second_boot_waits(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import engine_boot

    _patch_instance(monkeypatch)
    monkeypatch.setattr(
        engine_boot, "player_is_down", lambda inst: {"down": True, "why": "window_and_adb_gone"}
    )
    monkeypatch.setattr(engine_boot, "_capture_pids", lambda instance_id: [])
    monkeypatch.setattr(engine_boot, "_running_engines", lambda: (True, []))
    first = engine_boot.boot_dead_player("Nougat32_1", root=data_root)
    second = engine_boot.boot_dead_player("Nougat32_1", root=data_root)
    assert first["action"] == "boot"
    assert second["action"] == "cooldown"


def test_wedged_engine_is_stopped_before_launch(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import engine_boot

    _patch_instance(monkeypatch)
    monkeypatch.setattr(
        engine_boot, "player_is_down", lambda inst: {"down": True, "why": "window_and_adb_gone"}
    )
    monkeypatch.setattr(engine_boot, "_capture_pids", lambda instance_id: [])
    monkeypatch.setattr(engine_boot, "_running_engines", lambda: (True, ["Nougat32_1"]))
    stopped: list[str] = []

    def _stop(instance_id: str, **kwargs: object) -> dict[str, object]:
        stopped.append(instance_id)
        return {"ok": True}

    monkeypatch.setattr("tools.windows_lab.instances.stop_bluestacks", _stop)
    out = engine_boot.boot_dead_player("Nougat32_1", root=data_root)
    assert out["action"] == "boot"
    assert stopped == ["Nougat32_1"]


def test_seat_skips_launch_while_cooling(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import seat_agent

    monkeypatch.setattr(
        seat_agent, "_ensure_adb", lambda instance_id, root: {"ok": False, "connect": "no"}
    )
    monkeypatch.setattr(
        "tools.windows_lab.engine_boot.boot_dead_player",
        lambda instance_id, root: {"action": "cooldown"},
    )
    launched: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.instances.launch_bluestacks",
        lambda *a, **k: launched.append("launched"),
    )
    out = seat_agent._ensure_engine_adb("Nougat32_1", root=data_root)
    assert out["engine"] == "cooldown"
    assert out["launched"] is False
    assert launched == []


def test_seat_launches_after_the_boot_check(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.windows_lab import instances, seat_agent

    monkeypatch.setattr(
        seat_agent, "_ensure_adb", lambda instance_id, root: {"ok": False, "connect": "no"}
    )
    monkeypatch.setattr(
        "tools.windows_lab.engine_boot.boot_dead_player",
        lambda instance_id, root: {"action": "boot"},
    )
    monkeypatch.setattr(
        instances,
        "get_instance",
        lambda instance_id, root=None: {"id": instance_id, "engine": instance_id},
    )
    monkeypatch.setattr(instances, "wait_for_adb", lambda *a, **k: True)
    launched: list[str] = []
    monkeypatch.setattr(
        instances,
        "launch_bluestacks",
        lambda *a, **k: launched.append("launched") or {"pid": 1},
    )
    out = seat_agent._ensure_engine_adb("Nougat32_1", root=data_root)
    assert out["ok"] is True
    assert out["engine"] == "boot"
    assert launched == ["launched"]
