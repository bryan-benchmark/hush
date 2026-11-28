"""Known-fake HUSH ERROR emails must not send."""

from __future__ import annotations

from tools.windows_lab.notify import (
    SOFT_ALERT_EVENTS,
    _is_false_positive_alert,
    notify,
)


def test_soft_hang_and_booking_warmup_are_false_positives() -> None:
    assert _is_false_positive_alert(
        "adb_hang_classified", dedupe_key="Nougat32:adb_contended"
    )
    assert _is_false_positive_alert(
        "booking_no_tape",
        detail="stills_stale:1000000000s session=streamers_x",
    )
    assert _is_false_positive_alert(
        "booking_no_tape",
        detail="stills_stale:114s session=streamers_x holder_alive=True",
    )
    assert _is_false_positive_alert(
        "booking_no_tape",
        detail="booking x ESPN_US: stills_stale:114s session=y",
    )
    assert _is_false_positive_alert(
        "booking_wrong_channel",
        detail="on_screen='COLLEGE FOOTBALL : ARKANSAS AT TEXAS'",
    )
    assert _is_false_positive_alert(
        "audit_overdue",
        detail="resource busy: streamers_ESPN2_US_Nougat32_1",
    )
    assert _is_false_positive_alert(
        "audit_overdue",
        detail="US ABC SECTION resource busy: streamers_ON_AIR_CONTINUE_Nougat32",
    )
    assert _is_false_positive_alert(
        "audit_live_window_failed",
        detail="CBS session start failed: detached session did not claim lock",
    )
    assert _is_false_positive_alert(
        "record_off_live_sports",
        detail="CNN fail filler_audio_live ON_AIR_CONTINUE covering seat",
    )
    assert _is_false_positive_alert(
        "audit_live_window_failed",
        detail="session_start_already_running on Nougat32",
    )
    assert _is_false_positive_alert("dump_circuit_live_sports", detail="circuit open")
    assert _is_false_positive_alert(
        "booking_no_tape",
        detail="booking cfb ESPN_US on Nougat32: no_lock session=— holder_alive=None",
    )
    assert _is_false_positive_alert(
        "guide_open_failed",
        detail="ESPN job=x attempt=1/3 error=dump_circuit_open place=dump_dead hang=adb_contended",
    )
    assert (
        _is_false_positive_alert(
            "capture_dead",
            detail="pid gone mid-take",
        )
        is None
    )
    assert (
        _is_false_positive_alert(
            "adb_hang_classified",
            dedupe_key="Nougat32:device_offline",
        )
        is None
    )


def test_soft_alert_class_suppressed(monkeypatch, tmp_path) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        "tools.windows_lab.notify._send_email",
        lambda *a, **k: sent.append("email") or {"ok": True, "channel": "email"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify._send_sms",
        lambda *a, **k: sent.append("sms") or {"ok": True, "channel": "sms"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify._should_send", lambda *a, **k: True
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify.ensure_data_layout", lambda root=None: tmp_path
    )
    monkeypatch.delenv("HUSH_NOTIFY_SOFT", raising=False)
    (tmp_path / "indexes").mkdir(parents=True, exist_ok=True)
    assert "booking_wrong_channel" in SOFT_ALERT_EVENTS
    out = notify(
        "booking_wrong_channel",
        detail="anything",
        dedupe_key="Nougat32:ESPN_US",
        root=tmp_path,
    )
    assert out.get("skipped") is True
    assert out.get("reason") == "soft_alert_class"
    assert sent == []



def test_notify_skips_false_positive_without_sending(monkeypatch, tmp_path) -> None:
    sent: list[str] = []

    monkeypatch.setattr(
        "tools.windows_lab.notify._send_email",
        lambda *a, **k: sent.append("email") or {"ok": True, "channel": "email"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify._send_sms",
        lambda *a, **k: sent.append("sms") or {"ok": True, "channel": "sms"},
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify._should_send",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "tools.windows_lab.notify.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    (tmp_path / "indexes").mkdir(parents=True, exist_ok=True)

    out = notify(
        "adb_hang_classified",
        detail="adb_hang_classified:adb_contended on Nougat32",
        dedupe_key="Nougat32:adb_contended",
        root=tmp_path,
    )
    assert out.get("skipped") is True
    assert "false_positive" in str(out.get("reason") or "")
    assert sent == []
