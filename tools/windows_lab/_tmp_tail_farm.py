from pathlib import Path

p = Path(r"C:\OHushData\work\logs\farm_run.jsonl")
data = p.read_bytes()[-400_000:]
text = data.decode("utf-8", errors="replace")
lines = text.splitlines()
for line in lines[-80:]:
    if "2026-11-26T19:3" not in line and "2026-11-26T19:2" not in line:
        continue
    if any(k in line for k in ("channel_open", "open_local", "open_timeout", "seat", "Nougat32")):
        print(line[:500])
        print("---")
