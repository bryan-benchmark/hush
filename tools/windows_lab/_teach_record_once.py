"""One-shot: record getevent while owner does preview→fullscreen, then snap end."""

from __future__ import annotations

import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import ensure_data_layout
from .instances import _which_adb, adb, connect_adb, get_instance, load_registry


def main() -> int:
    root = ensure_data_layout()
    probe = root / "work" / "teach_atoms" / "preview_to_fullscreen"
    stamp = (probe / "stamp.txt").read_text(encoding="utf-8").strip()
    inst = get_instance("Nougat32", root)
    connect_adb(inst)
    reg = load_registry(root)
    adb_bin = _which_adb(reg)
    serial = str(inst.get("adb_serial") or f"127.0.0.1:{inst.get('adb_port', 5555)}")
    log = probe / f"{stamp}_getevent.txt"
    go = probe / f"{stamp}_GO.txt"
    go.write_text("GO " + datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    cmd = [adb_bin, "-s", serial, "shell", "getevent", "-t"]
    print("RECORDING 25s — click/double-click now", flush=True)
    print(" ", " ".join(cmd), "->", log, flush=True)
    with log.open("w", encoding="utf-8", errors="replace") as f:
        f.write(f"# teach getevent start {datetime.now(timezone.utc).isoformat()}\n")
        f.flush()
        proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, text=True)
        time.sleep(25)
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        f.write(f"\n# teach getevent end {datetime.now(timezone.utc).isoformat()}\n")
    print("getevent_bytes", log.stat().st_size, flush=True)
    adb(inst, ["shell", "screencap", "-p", "/sdcard/ohush_teach_end.png"], timeout=20)
    end = probe / f"{stamp}_end_fullscreen.png"
    adb(inst, ["pull", "/sdcard/ohush_teach_end.png", str(end)], timeout=20)
    adb(inst, ["shell", "uiautomator", "dump", "/sdcard/ohush_teach_end.xml"], timeout=25)
    adb(
        inst,
        ["pull", "/sdcard/ohush_teach_end.xml", str(probe / f"{stamp}_end_fullscreen.xml")],
        timeout=15,
    )
    print("end_png", end.is_file(), end.stat().st_size if end.is_file() else 0, flush=True)
    print("DONE", stamp, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
