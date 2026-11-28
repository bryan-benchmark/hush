"""Unit tests for capture-RAM reclaim classifiers (no live kills)."""

from __future__ import annotations

from tools.windows_lab.reclaim_capture_ram import (
    _instance_from_cmd,
    _is_pytest_cmd,
    _session_token,
)


def test_pytest_cmd_detects_temp_leak():
    cmd = (
        r'ffmpeg -i "title=BlueStacks" '
        r"C:\Users\faceo\AppData\Local\Temp\pytest-of-faceo\pytest-113\stills\x.jpg"
    )
    assert _is_pytest_cmd(cmd) is True


def test_pytest_cmd_ignores_real_auth():
    cmd = (
        r"ffmpeg ... C:\OHushData\authorized_sources\\"
        r"streamers_20261120T173740Z_CNN_US_Nougat32_1\stills\x.jpg"
    )
    assert _is_pytest_cmd(cmd) is False


def test_session_token_extract():
    cmd = r"C:\OHushData\authorized_sources\streamers_20261120T173740Z_CNN_US_Nougat32_1\audio.wav"
    assert _session_token(cmd) == "streamers_20261120T173740Z_CNN_US_Nougat32_1"


def test_instance_from_session_start():
    cmd = (
        r"python -m tools.windows_lab session start --source streamers "
        r"--instance Nougat32 --channel ESPN_US"
    )
    assert _instance_from_cmd(cmd) == "Nougat32"


def test_instance_from_session_folder():
    cmd = (
        r"ProcessLoopbackNative.exe 1 900 "
        r"C:\OHushData\authorized_sources\streamers_20261120T173740Z_CNN_US_Nougat32_1\a.wav"
    )
    assert _instance_from_cmd(cmd) == "Nougat32_1"
