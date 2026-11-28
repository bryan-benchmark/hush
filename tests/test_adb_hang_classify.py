"""Unit tests for forced ADB hang class enums (no live ADB)."""

from __future__ import annotations

from tools.windows_lab.adb_hang_classify import (
    HANG_CLASSES,
    classify_adb_hang,
    ensure_attributed_or_page_unattributed,
)


def test_hang_classes_locked():
    assert HANG_CLASSES == frozenset(
        {
            "device_offline",
            "adb_contended",
            "emulator_wedged",
            "host_ram_starved",
            "uiautomator_hang",
            "unknown",
        }
    )


def test_classify_device_offline_from_probe():
    d = classify_adb_hang(adb={"offline": True, "state": "offline"})
    assert d["class"] == "device_offline"


def test_classify_device_offline_from_error_blob():
    d = classify_adb_hang(
        dump_reason="timeout",
        dump_error="error: device offline",
        adb={"state": "device", "offline": False},
    )
    assert d["class"] == "device_offline"


def test_classify_host_ram_starved_beats_contend():
    d = classify_adb_hang(
        dump_reason="timeout",
        adb={"state": "device", "offline": False},
        ram={"starved": True, "avail_gb": 0.1},
        contend={"contended": True, "events": 9},
    )
    assert d["class"] == "host_ram_starved"


def test_classify_adb_contended():
    d = classify_adb_hang(
        dump_reason="timeout",
        adb={"state": "device", "offline": False},
        ram={"starved": False},
        contend={"contended": True, "events": 4, "distinct_callers": ["a", "b"]},
    )
    assert d["class"] == "adb_contended"


def test_classify_emulator_wedged():
    d = classify_adb_hang(
        dump_reason="empty_hierarchy",
        adb={"state": "device", "offline": False},
        ram={"starved": False},
        contend={"contended": False},
        emu={"responding": False, "pids": [1]},
    )
    assert d["class"] == "emulator_wedged"


def test_classify_uiautomator_hang_on_timeout():
    d = classify_adb_hang(
        dump_reason="timeout",
        dump_error="uiautomator dump timed out",
        adb={"state": "device", "offline": False},
        ram={"starved": False},
        contend={"contended": False},
        emu={"responding": True},
    )
    assert d["class"] == "uiautomator_hang"


def test_classify_uiautomator_hang_empty_hierarchy():
    d = classify_adb_hang(
        dump_reason="empty_hierarchy",
        adb={"state": "device", "offline": False},
        ram={"starved": False},
        contend={"contended": False},
        emu={"responding": True},
    )
    assert d["class"] == "uiautomator_hang"


def test_classify_unknown_fallback():
    d = classify_adb_hang(
        dump_reason="something_else",
        adb={"state": "device", "offline": False},
        ram={"starved": False},
        contend={"contended": False},
        emu={"responding": True},
    )
    assert d["class"] == "unknown"


def test_ensure_attributed_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    receipt = {
        "attributed": True,
        "class": "uiautomator_hang",
        "open_id": "open_abc",
        "instance_id": "Nougat32",
    }
    out = ensure_attributed_or_page_unattributed(
        receipt=receipt,
        instance_id="Nougat32",
        open_id="open_abc",
        root=tmp_path,
    )
    assert out["ok"] is True
    assert out["unattributed"] is False


def test_ensure_unattributed_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "tools.windows_lab.adb_hang_classify.ensure_data_layout",
        lambda root=None: tmp_path,
    )
    calls: list[tuple] = []

    def fake_notify(event, **kwargs):
        calls.append((event, kwargs.get("detail")))
        return {"ok": True, "event": event}

    monkeypatch.setattr(
        "tools.windows_lab.notify.notify",
        fake_notify,
    )
    out = ensure_attributed_or_page_unattributed(
        receipt=None,
        instance_id="Nougat32",
        open_id="open_xyz",
        root=tmp_path,
        context="unit",
    )
    assert out["unattributed"] is True
    assert calls and calls[0][0] == "guide_open_failed_unattributed"
