"""Double-tap FOX NEWS + CNN rows → fullscreen. No Back after."""

from __future__ import annotations

import re
import time
from pathlib import Path

from .config import ensure_data_layout
from .instances import adb, connect_adb, get_instance, wait_for_adb
from .streamers_open import _texts
from .ui_dump import dump_ui_soft


def _xy(ui, label: str):
    for n in ui.iter("node"):
        if (n.attrib.get("text") or "").strip() != label:
            continue
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.attrib.get("bounds") or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        return (x1 + x2) // 2, (y1 + y2) // 2
    return None


def dbl(iid: str, labels: list[str]) -> dict:
    root = ensure_data_layout()
    probe = root / "work" / "simple_news" / "hold_fs"
    probe.mkdir(parents=True, exist_ok=True)
    inst = get_instance(iid, root)
    connect_adb(inst)
    wait_for_adb(inst, seconds=20)
    ui = dump_ui_soft(inst, probe / f"{iid}.xml", caller="hold_fs")
    texts = _texts(ui)
    chosen = next((l for l in labels if l in texts), None)
    xy = _xy(ui, chosen) if chosen else None
    if not xy:
        return {"ok": False, "iid": iid, "error": "not_visible", "texts": texts[:12]}
    x, y = xy
    adb(inst, ["shell", "input", "tap", str(x), str(y)])
    time.sleep(0.15)
    adb(inst, ["shell", "input", "tap", str(x), str(y)])
    time.sleep(1.8)
    dest = probe / f"{iid}_fs.png"
    adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_fs.png"], timeout=20)
    adb(inst, ["pull", "/sdcard/ohush_fs.png", str(dest)], timeout=15)
    print(iid, "double-tapped", chosen, xy, "png", dest.stat().st_size if dest.is_file() else 0, flush=True)
    return {"ok": True, "iid": iid, "chosen": chosen, "xy": xy, "png": str(dest)}


def main() -> int:
    print(dbl("Nougat32", ["US: FOX NEWS", "FOX NEWS"]))
    print(dbl("Nougat32_1", ["US: CNN", "CNN"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
