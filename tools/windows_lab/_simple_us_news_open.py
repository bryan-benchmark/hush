"""Stupid-simple: Back to rail → tap US NEWS → tap child → center."""

from __future__ import annotations

import time
from pathlib import Path

from .config import ensure_data_layout
from .instances import adb, connect_adb, get_instance, launch_bluestacks, list_running_engines, wait_for_adb
from .streamers_open import _tap_text, _texts
from .ui_dump import dump_ui_soft


PARENTS = {
    "US NEWS",
    "US SPORTS",
    "US ENTERTAINMENT",
    "US MOVIES",
    "US KIDS",
    "US ABC SECTION",
    "US CBS SECTION",
    "US NBC SECTION",
    "US FOX SECTION",
    "All channels",
}


def _dump(inst, path: Path):
    return dump_ui_soft(inst, path, caller="simple_us_news")


def back_until_rail(inst, probe: Path, tag: str):
    texts: list[str] = []
    ui = None
    for i in range(8):
        ui = _dump(inst, probe / f"{tag}_b{i}.xml")
        texts = _texts(ui)
        n_parents = sum(1 for t in texts if t in PARENTS)
        print(f"  {tag} back{i}: parents={n_parents} head={texts[:8]}", flush=True)
        if "US NEWS" in texts or n_parents >= 3:
            return ui, texts
        adb(inst, ["shell", "input", "keyevent", "4"])
        time.sleep(0.65)
    return ui, texts


def open_child(instance_id: str, aliases: list[str]) -> dict:
    root = ensure_data_layout()
    probe = root / "work" / "simple_news" / instance_id
    probe.mkdir(parents=True, exist_ok=True)
    inst = get_instance(instance_id, root)
    launch_bluestacks(inst, launch_app=True)
    connect_adb(inst)
    if not wait_for_adb(inst, seconds=40):
        return {"ok": False, "error": "adb", "instance_id": instance_id}
    print(f"{instance_id}: back to rail", flush=True)
    ui, texts = back_until_rail(inst, probe, "start")
    if "All channels" in texts:
        _tap_text(inst, ui, "All channels")
        time.sleep(0.7)
        ui = _dump(inst, probe / "all.xml")
        texts = _texts(ui)

    # From FOX/CBS area, US NEWS is *above* — swipe rail content downward.
    for i in range(24):
        if "US NEWS" in texts:
            print(f"{instance_id}: tap US NEWS", flush=True)
            _tap_text(inst, ui, "US NEWS")
            time.sleep(1.1)
            break
        adb(inst, ["shell", "input", "swipe", "300", "220", "300", "800", "450"])
        time.sleep(0.4)
        ui = _dump(inst, probe / f"rail_{i}.xml")
        texts = _texts(ui)
    else:
        return {"ok": False, "error": "US NEWS missing", "texts": texts[:20], "instance_id": instance_id}

    ui = _dump(inst, probe / "in_news.xml")
    texts = _texts(ui)
    print(f"{instance_id}: in news head={texts[:16]}", flush=True)

    chosen = next((a for a in aliases if a in texts), None)
    if not chosen:
        for j in range(30):
            chosen = next((a for a in aliases if a in texts), None)
            if chosen:
                break
            adb(inst, ["shell", "input", "swipe", "900", "820", "900", "280", "400"])
            time.sleep(0.35)
            ui = _dump(inst, probe / f"grid_{j}.xml")
            texts = _texts(ui)
    if not chosen:
        return {"ok": False, "error": f"no {aliases}", "texts": texts[:25], "instance_id": instance_id}

    print(f"{instance_id}: tap {chosen} + center", flush=True)
    _tap_text(inst, ui, chosen)
    time.sleep(0.4)
    adb(inst, ["shell", "input", "keyevent", "23"])
    time.sleep(1.6)
    ui = _dump(inst, probe / "after.xml")
    texts = _texts(ui)
    # Still on guide? center once more.
    if "US NEWS" in texts or sum(1 for t in texts if t.startswith("US:")) >= 4:
        adb(inst, ["shell", "input", "keyevent", "23"])
        time.sleep(1.4)
        ui = _dump(inst, probe / "after2.xml")
        texts = _texts(ui)
    return {"ok": True, "chosen": chosen, "texts_head": texts[:12], "instance_id": instance_id}


def main() -> int:
    print("engines", list_running_engines(), flush=True)
    fox = open_child("Nougat32", ["US: FOX NEWS", "FOX NEWS"])
    print("FOX", fox, flush=True)
    cnn = open_child("Nougat32_1", ["US: CNN", "CNN"])
    print("CNN", cnn, flush=True)
    return 0 if fox.get("ok") and cnn.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
