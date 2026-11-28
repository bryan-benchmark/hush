from pathlib import Path
import xml.etree.ElementTree as ET

from tools.windows_lab.streamers_dpad_stack import classify_stack
from tools.windows_lab.streamers_nav import classify_place
from tools.windows_lab.streamers_open import _texts

d = Path(r"C:\OHushData\work\dpad_stack\run_20261121T115325Z")
for p in sorted(d.rglob("*.xml")):
    try:
        t = _texts(ET.parse(p).getroot())
    except Exception as e:  # noqa: BLE001
        print(p.name, "ERR", e)
        continue
    if "DUMP_FAILED" in t:
        print(p.relative_to(d), "DUMP_FAILED")
        continue
    place = classify_place(t).get("place")
    stack = classify_stack(t, place)
    print(
        f"{p.relative_to(d)} | {place}/{stack} | "
        f"stereo={'STEREO' in ' '.join(t).upper()} | "
        f"channels_list={'Channels list' in t or 'channels list' in ' '.join(t).lower()} | "
        f"kids={[x for x in t if x.startswith('US: ')][:4]} | "
        f"head={t[:8]}"
    )
