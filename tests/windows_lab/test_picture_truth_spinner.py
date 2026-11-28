"""Picture-truth: error_ui / STREAM OFFLINE must enter the spinner ladder."""

from __future__ import annotations

from tools.windows_lab.heartbeat_fix import _is_spinner_fail


def test_error_ui_is_spinnerish() -> None:
    assert _is_spinner_fail("error_ui:\\boffline\\b") is True
    assert _is_spinner_fail("error_ui:stream offline,retry") is True


def test_probe_hits_make_spinnerish() -> None:
    probe = {
        "failing": True,
        "reason": "error_ui:\\boffline\\b",
        "picture": {
            "down": True,
            "hits": [r"\boffline\b"],
            "reason": "error_ui:\\boffline\\b",
        },
    }
    assert _is_spinner_fail(probe["reason"], probe) is True


def test_healthy_reason_not_spinnerish() -> None:
    assert _is_spinner_fail("ok") is False
    assert _is_spinner_fail("stale_stills", {"ok": True, "picture": {"down": False}}) is False
