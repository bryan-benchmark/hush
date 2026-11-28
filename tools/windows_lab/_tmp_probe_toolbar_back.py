"""Probe Streamers top toolbar for a Back control; print candidates."""
from __future__ import annotations

import re
import time
from pathlib import Path

from tools.windows_lab.instances import (
    adb,
    connect_adb,
    get_instance,
    launch_bluestacks,
    list_running_engines,
    stop_bluestacks,
    wait_for_adb,
)
from tools.windows_lab.streamers_nav import classify_place
from tools.windows_lab.streamers_open import _texts
from tools.windows_lab.ui_dump import dump_ui_soft

IID = "Nougat32"


def main() -> int:
    if "Nougat32_1" in list_running_engines():
        stop_bluestacks("Nougat32_1", hard=True, wait_sec=45)
        time.sleep(2)
    # Soft relaunch app first; if dump dead, hard restart instance
    i = get_instance(IID)
    if IID not in list_running_engines():
        launch_bluestacks(i, launch_app=True)
        time.sleep(20)
    else:
        launch_bluestacks(i, launch_app=True)
        time.sleep(3)
    connect_adb(i)
    wait_for_adb(i, 40)
    probe = Path(r"C:\OHushData\work\h3_swipe_vs_dpad\_toolbar_probe")
    probe.mkdir(parents=True, exist_ok=True)
    ui = dump_ui_soft(i, probe / "ui.xml", caller="toolbar_probe", tries=1)
    texts = _texts(ui)
    place = classify_place(texts).get("place")
    print("place", place, "n", len(texts), "head", texts[:20])
    if "DUMP_FAILED" in texts:
        print("dump dead — hard restart Nougat32")
        stop_bluestacks(IID, hard=True, wait_sec=60)
        time.sleep(3)
        launch_bluestacks(get_instance(IID), launch_app=True)
        time.sleep(22)
        i = get_instance(IID)
        connect_adb(i)
        wait_for_adb(i, 50)
        for _ in range(3):
            adb(i, ["shell", "input", "keyevent", "4"], timeout=10)
            time.sleep(0.8)
        ui = dump_ui_soft(i, probe / "ui2.xml", caller="toolbar_probe2", tries=1)
        texts = _texts(ui)
        place = classify_place(texts).get("place")
        print("after restart place", place, "n", len(texts), "head", texts[:20])

    cands = []
    for n in ui.iter("node"):
        b = n.attrib.get("bounds") or ""
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", b)
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        text = (n.attrib.get("text") or "").strip()
        desc = (n.attrib.get("content-desc") or "").strip()
        cls = (n.attrib.get("class") or "").split(".")[-1]
        click = n.attrib.get("clickable") == "true"
        blob = f"{text} {desc}".lower()
        top = y2 <= 160
        backish = any(
            k in blob
            for k in ("back", "navigate up", "nav up", "up button", "arrow")
        )
        if top and (click or backish or cls in {"ImageButton", "ImageView", "Button"}):
            cands.append(
                {
                    "bounds": b,
                    "xy": [(x1 + x2) // 2, (y1 + y2) // 2],
                    "click": click,
                    "cls": cls,
                    "text": text,
                    "desc": desc,
                    "backish": backish,
                }
            )
    print("top candidates", len(cands))
    for c in cands[:40]:
        print(c)
    # also list ANY backish anywhere
    print("--- any backish ---")
    for n in ui.iter("node"):
        text = (n.attrib.get("text") or "").strip()
        desc = (n.attrib.get("content-desc") or "").strip()
        blob = f"{text} {desc}".lower()
        if any(k in blob for k in ("back", "navigate up")) and "backup" not in blob and "back up" not in blob:
            print(text, desc, n.attrib.get("bounds"), n.attrib.get("clickable"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
