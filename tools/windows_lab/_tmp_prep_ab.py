from tools.windows_lab.instances import (
    stop_bluestacks,
    list_running_engines,
    get_instance,
    connect_adb,
    wait_for_adb,
    adb,
    launch_bluestacks,
)
import time

print("before", list_running_engines())
if "Nougat32_1" in list_running_engines():
    print(stop_bluestacks("Nougat32_1", hard=True, wait_sec=60))
time.sleep(2)
print("after", list_running_engines())
if "Nougat32" not in list_running_engines():
    i = get_instance("Nougat32")
    print(launch_bluestacks(i, launch_app=True))
    time.sleep(20)
i = get_instance("Nougat32")
connect_adb(i)
wait_for_adb(i, 60)
for _ in range(3):
    adb(i, ["shell", "input", "keyevent", "4"], timeout=10)
    time.sleep(0.8)
rc, out = adb(i, ["shell", "uiautomator", "dump", "/sdcard/ohush_probe.xml"], timeout=40)
print("dump", rc, (out or "")[:120])
