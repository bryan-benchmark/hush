"""L0/L1 UI gesture contract — classify, mock ADB sequences, key denylist.

No live emulator required. Run:
  python -m pytest tools/windows_lab/test_ui_gestures.py -q
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tools.windows_lab.streamers_open import SEARCH_LONGPRESS_MS
from tools.windows_lab.streamers_recover import (
    ALLOWED_ADB_KEYEVENTS,
    FORBIDDEN_ADB_KEYEVENTS,
    classify,
    channel_hop_and_back,
    jiggle_stuck_player,
    rematchimize_longpress_enabled,
    rematchimize_player,
    _fix_power_dialog,
)
from tools.windows_lab.vision_screen_coach import _parse_coach_json, validate_hint

LAB_ROOT = Path(__file__).resolve().parent


def _keyevents_from_calls(calls: list[Any]) -> list[tuple[str, ...]]:
    """Extract (mode, code) from mocked adb(['shell','input','keyevent', ...])."""
    out: list[tuple[str, ...]] = []
    for c in calls:
        args = c.args[1] if c.args and len(c.args) > 1 else None
        if not isinstance(args, (list, tuple)):
            continue
        if len(args) >= 4 and args[0] == "shell" and args[1] == "input" and args[2] == "keyevent":
            if args[3] == "--longpress" and len(args) >= 5:
                out.append(("--longpress", str(args[4])))
            else:
                out.append(("key", str(args[3])))
    return out


def _swipes_from_calls(calls: list[Any]) -> list[tuple[str, ...]]:
    out: list[tuple[str, ...]] = []
    for c in calls:
        args = c.args[1] if c.args and len(c.args) > 1 else None
        if not isinstance(args, (list, tuple)):
            continue
        if len(args) >= 8 and args[0] == "shell" and args[1] == "input" and args[2] == "swipe":
            out.append(tuple(str(x) for x in args[3:8]))
    return out


# --- L0: classify / power dialog ---


def test_classify_power_dialog() -> None:
    kind = classify(["Power off", "Restart", "Humana", "888-311-3528"])
    assert kind == "power_dialog"


def test_classify_power_off_alone_is_not_power_dialog() -> None:
    # Need both Power off + Restart (Android sheet).
    assert classify(["Power off", "Some channel"]) != "power_dialog"


def test_fix_power_dialog_only_backs_twice() -> None:
    inst = {"id": "Nougat32"}
    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.time.sleep"
    ):
        out = _fix_power_dialog(inst, {"kind": "power_dialog", "texts": ["Power off", "Restart"]}, Path("."))
    assert out["action"] == "dismiss_power_dialog"
    keys = _keyevents_from_calls(mock_adb.call_args_list)
    assert keys == [("key", "4"), ("key", "4")]
    # Never taps Power off / Restart.
    for c in mock_adb.call_args_list:
        joined = " ".join(str(x) for x in (c.args[1] if len(c.args) > 1 else []))
        assert "Power" not in joined
        assert "tap" not in joined


def test_jiggle_emits_dpad_up_down() -> None:
    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.time.sleep"
    ):
        out = jiggle_stuck_player({"id": "Nougat32"})
    assert out["keys"] == [19, 20]
    assert _keyevents_from_calls(mock_adb.call_args_list) == [("key", "19"), ("key", "20")]


def test_channel_hop_emits_166_167() -> None:
    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.time.sleep"
    ):
        out = channel_hop_and_back({"id": "Nougat32"}, dwell_s=1.5)
    assert out["action"] == "channel_hop_and_back"
    assert _keyevents_from_calls(mock_adb.call_args_list) == [("key", "166"), ("key", "167")]


# --- Rematchimize longpress gate ---


def test_rematchimize_longpress_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OHUSH_REMATCHIMIZE_LONGPRESS", raising=False)
    assert rematchimize_longpress_enabled() is False


def test_rematchimize_skips_longpress_when_gated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OHUSH_REMATCHIMIZE_LONGPRESS", "0")
    inst = {"id": "Nougat32"}
    kinds = iter(["guide", "guide", "guide"])  # never picture-ready

    def fake_snapshot(*_a, **_k):
        return {"kind": next(kinds, "guide")}

    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.time.sleep"
    ), patch("tools.windows_lab.streamers_recover.snapshot", side_effect=fake_snapshot), patch(
        "tools.windows_lab.streamers_nav.atom_double_open_channel",
        return_value={"xy": None},
    ), patch(
        "tools.windows_lab.streamers_recover._dump_ui",
        side_effect=RuntimeError("no ui"),
    ):
        out = rematchimize_player(inst)
    assert out["action"] == "rematchimize_longpress_skipped"
    assert out["ok"] is False
    keys = _keyevents_from_calls(mock_adb.call_args_list)
    assert ("--longpress", "4") not in keys
    assert ("key", "23") in keys  # dpad center still tried


def test_rematchimize_longpress_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OHUSH_REMATCHIMIZE_LONGPRESS", "1")
    inst = {"id": "Nougat32"}

    def fake_snapshot(*_a, **_k):
        return {"kind": "guide"}

    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.time.sleep"
    ), patch("tools.windows_lab.streamers_recover.snapshot", side_effect=fake_snapshot), patch(
        "tools.windows_lab.streamers_nav.atom_double_open_channel",
        return_value={"xy": None},
    ), patch(
        "tools.windows_lab.streamers_recover._dump_ui",
        side_effect=RuntimeError("no ui"),
    ):
        out = rematchimize_player(inst)
    assert out["action"] == "rematchimize_longpress_back"
    assert ("--longpress", "4") in _keyevents_from_calls(mock_adb.call_args_list)


def test_rematchimize_skips_when_already_player() -> None:
    with patch("tools.windows_lab.streamers_recover.adb") as mock_adb, patch(
        "tools.windows_lab.streamers_recover.snapshot",
        return_value={"kind": "player_fullscreen"},
    ):
        out = rematchimize_player({"id": "Nougat32"})
    assert out["action"] == "rematchimize_already_player"
    assert mock_adb.call_count == 0


def test_search_longpress_ms_contract() -> None:
    assert SEARCH_LONGPRESS_MS == 2800
    # Source still uses the named constant (not a magic shorter hold).
    src = (LAB_ROOT / "streamers_open.py").read_text(encoding="utf-8")
    assert "SEARCH_LONGPRESS_MS" in src
    assert re.search(r'swipe.*SEARCH_LONGPRESS_MS|str\(SEARCH_LONGPRESS_MS\)', src)


# --- Key denylist (static) ---


def _iter_lab_py() -> list[Path]:
    skip = {"test_", "__pycache__"}
    out: list[Path] = []
    for p in LAB_ROOT.glob("*.py"):
        if any(p.name.startswith(s) for s in skip if s != "__pycache__"):
            if p.name.startswith("test_"):
                continue
        out.append(p)
    return out


def test_forbidden_keyevents_not_in_production_paths() -> None:
    """Fail if KEYCODE HOME/POWER/MENU appear as live keyevent args outside EXAMPLE."""
    bad: list[str] = []
    pat = re.compile(
        r"""keyevent["']?\s*,\s*["']?(?:--longpress["']?\s*,\s*["']?)?(3|26|82)\b"""
        r"""|keyevent["']?\s*,\s*["'](?:3|26|82)["']"""
        r"""|["']keyevent["']\s*,\s*["'](?:3|26|82)["']"""
        r"""|input["']\s*,\s*["']keyevent["']\s*,\s*["'](?:3|26|82)["']""",
        re.I,
    )
    # Also catch list literals: "keyevent", "26"
    lit = re.compile(r'["\']keyevent["\']\s*,\s*["\'](?:--longpress["\']\s*,\s*["\'])?(3|26|82)["\']')
    for p in _iter_lab_py():
        text = p.read_text(encoding="utf-8", errors="ignore")
        # EXAMPLE recipes / comments documenting forbid are OK if marked.
        if "EXAMPLE" in text and p.name in {"channel.py"}:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if "FORBIDDEN" in line or "must never" in line.lower():
                continue
            if lit.search(line) or pat.search(line):
                bad.append(f"{p.name}:{i}:{line.strip()[:120]}")
    assert not bad, "forbidden keyevents in production:\n" + "\n".join(bad)


def test_allowed_keycode_set_matches_contract() -> None:
    assert 4 in ALLOWED_ADB_KEYEVENTS
    assert 23 in ALLOWED_ADB_KEYEVENTS
    assert 26 in FORBIDDEN_ADB_KEYEVENTS
    assert ALLOWED_ADB_KEYEVENTS.isdisjoint(FORBIDDEN_ADB_KEYEVENTS)


# --- L2 VL replay (no Ollama) ---


def test_vl_parse_and_reject_invented_tap() -> None:
    raw = _parse_coach_json(
        '{"place":"player","parent":null,"child_or_query":null,'
        '"next_atom":"click_xy_400_300","confidence":0.99,"detail":"tap power"}'
    )
    hint = validate_hint(raw)
    assert hint["next_atom"] == "none"
    assert hint["accepted"] is False


def test_vl_parse_accepts_allowlisted_back() -> None:
    raw = _parse_coach_json(
        '{"place":"epg_grid","parent":"US NEWS","child_or_query":"US: FOX NEWS",'
        '"next_atom":"back","confidence":0.8,"detail":"power sheet"}'
    )
    hint = validate_hint(raw, goal_parent="US NEWS", goal_child="US: FOX NEWS")
    assert hint["accepted"] is True
    assert hint["next_atom"] == "back"


def test_vl_replay_from_coach_log_if_present() -> None:
    """Replay a few real coach raw strings when the live log exists."""
    log = Path(r"C:\OHushData\indexes\vision_screen_coach.jsonl")
    if not log.is_file():
        pytest.skip("no vision_screen_coach.jsonl")
    rows = 0
    accepted = 0
    invented = 0
    with log.open(encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if rows >= 40:
                break
            try:
                row = json.loads(line)
            except Exception:
                continue
            raw_text = row.get("raw") or row.get("model_raw") or ""
            if not isinstance(raw_text, str) or len(raw_text) < 8:
                hint_in = row.get("hint") or row.get("parsed")
                if isinstance(hint_in, dict):
                    hint = validate_hint(hint_in)
                    rows += 1
                    if hint.get("accepted"):
                        accepted += 1
                    raw_atom = str(hint_in.get("next_atom") or "")
                    if hint.get("next_atom") == "none" and raw_atom not in {
                        "none",
                        "back",
                        "ensure_guide",
                        "tap_all_channels",
                        "open_section",
                        "open_row",
                        "keyevent_open",
                        "rematchimize",
                        "",
                    }:
                        invented += 1
                continue
            parsed = _parse_coach_json(raw_text)
            hint = validate_hint(parsed)
            rows += 1
            if hint.get("accepted"):
                accepted += 1
    # Contract: invented free-form atoms must never become accepted.
    assert invented == 0


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
