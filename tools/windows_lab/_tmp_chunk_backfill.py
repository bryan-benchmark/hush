"""One-shot: ship pending WAVs for tonight's CFB sessions (sequential)."""

from __future__ import annotations

from pathlib import Path

from tools.windows_lab.chunk_ship import pending_wavs, ship_wav
from tools.windows_lab.config import ensure_data_layout


def main() -> None:
    root = ensure_data_layout()
    log = root / "indexes" / "chunk_ship_backfill.log"
    dirs = [
        root / "authorized_sources" / "streamers_20261122T004541Z_ESPN_US_Nougat32",
        root / "authorized_sources" / "streamers_20261122T004541Z_ESPN2_US_Nougat32_1",
    ]

    def say(msg: str) -> None:
        print(msg, flush=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(msg + "\n")

    say("backfill_start")
    ok = fail = 0
    for sdir in dirs:
        if not sdir.is_dir():
            say(f"missing {sdir}")
            continue
        for name in pending_wavs(sdir):
            say(f"ship {sdir.name}/{name}")
            out = ship_wav(sdir, name, background=False)
            if out.get("ok") and out.get("cloud_verified"):
                ok += 1
                say(f" ok {name}")
            else:
                fail += 1
                say(f" FAIL {name} {(out.get('error') or '')[:240]}")
    say(f"backfill_done ok={ok} fail={fail}")


if __name__ == "__main__":
    main()
