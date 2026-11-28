"""Focus NFL T on left rail, then swipe rail until US SPORTS."""
from __future__ import annotations

import time

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.instances import adb, connect_adb, get_instance, wait_for_adb
from tools.windows_lab.streamers_dpad_stack import _tap_if_visible, observe_stack

root = ensure_data_layout()
inst = get_instance("Nougat32", root)
connect_adb(inst)
wait_for_adb(inst, 30)
probe = root / "work" / "dpad_stack" / "_find_sports4"

# Soft relaunch to top rail
adb(
    inst,
    [
        "shell",
        "monkey",
        "-p",
        "ar.tvplayer.tv",
        "-c",
        "android.intent.category.LAUNCHER",
        "1",
    ],
    timeout=20,
)
time.sleep(3.5)
obs = observe_stack(inst, probe / "0", "0")
texts = obs.get("all_texts") or []
print("start labels", [t for t in texts if t.startswith("US ") or t.startswith("NFL") or t in ("Favorites", "All channels", "HOLIDAY SECTION", "PPV SECTION")])

# Tap bottom-most visible rail chip to focus rail
for label in ("NFL T", "NFL Y", "NFL A", "NFL TEAMS/CHANNELS", "Favorites"):
    if label in texts:
        print("tap", label, _tap_if_visible(inst, obs.get("ui"), label))
        time.sleep(0.7)
        obs = observe_stack(inst, probe / f"tap_{label.replace('/', '_')}", "tap")
        texts = obs.get("all_texts") or []
        print(" after", [t for t in texts if t.startswith("US ") or t.startswith("NFL") or t in ("Favorites", "All channels", "HOLIDAY SECTION")])
        break

for i in range(20):
    texts = obs.get("all_texts") or []
    if "US SPORTS" in texts:
        print("FOUND", i, [t for t in texts if t.startswith("US ")])
        break
    # Short swipes on rail column only
    adb(inst, ["shell", "input", "swipe", "580", "700", "580", "400", "180"], timeout=10)
    time.sleep(0.25)
    obs = observe_stack(inst, probe / f"s{i}", f"s{i}")
    texts = obs.get("all_texts") or []
    labels = [
        t
        for t in texts
        if t.startswith("US ")
        or t.startswith("NFL")
        or t in ("Favorites", "All channels", "HOLIDAY SECTION", "PPV SECTION")
    ]
    print(i, labels[:20])
else:
    print("NOT FOUND")
