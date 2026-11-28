"""Remove desk_tick.lock if holder PID is dead."""
from __future__ import annotations

import json
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore

LOCK = Path(r"C:\OHushData\farm\desk_tick.lock")


def main() -> int:
    if not LOCK.exists():
        print("no lock")
        return 0
    data = json.loads(LOCK.read_text(encoding="utf-8"))
    pid = int(data.get("pid") or 0)
    alive = False
    if psutil is not None and pid:
        alive = psutil.pid_exists(pid)
        if alive:
            try:
                p = psutil.Process(pid)
                cmd = " ".join(p.cmdline() or [])
                print("alive pid", pid, "cmd", cmd[:160])
            except Exception as e:  # noqa: BLE001
                print("alive pid", pid, "detail_err", e)
    else:
        print("psutil missing; forcing remove of", pid)
        alive = False
    if alive:
        print("not removing")
        return 1
    LOCK.unlink()
    print("removed stale lock holder", pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
