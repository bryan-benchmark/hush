"""Run DPAD stack live tests; hard-heal only if dumps/home are dead."""
from __future__ import annotations

import time

from tools.windows_lab.config import ensure_data_layout
from tools.windows_lab.instances import (
    connect_adb,
    get_instance,
    launch_bluestacks,
    list_running_engines,
    stop_bluestacks,
    wait_for_adb,
)
from tools.windows_lab.streamers_dpad_stack import (
    _monkey_streamers,
    observe_stack,
    run_live_stack_tests,
)

IID = "Nougat32"


def main() -> int:
    root = ensure_data_layout()
    if "Nougat32_1" in list_running_engines():
        print("stop Nougat32_1", stop_bluestacks("Nougat32_1", hard=True, wait_sec=45))
        time.sleep(2)

    inst = get_instance(IID, root)
    if IID not in list_running_engines():
        launch_bluestacks(inst, launch_app=True)
        time.sleep(22)
    connect_adb(inst)
    wait_for_adb(inst, 40)
    obs = observe_stack(inst, root / "work" / "dpad_stack" / "_heal_pre", "pre")
    print("pre", obs.get("stack"), obs.get("texts_head")[:14])
    texts = obs.get("all_texts") or []
    if obs.get("stack") in ("dump_dead", "bluestacks_home") or "DUMP_FAILED" in texts:
        print("hard stop", IID)
        stop_bluestacks(IID, hard=True, wait_sec=60)
        time.sleep(3)
        inst = get_instance(IID, root)
        launch_bluestacks(inst, launch_app=True)
        time.sleep(25)
        connect_adb(inst)
        wait_for_adb(inst, 50)
        _monkey_streamers(inst)
        time.sleep(2)
        obs = observe_stack(inst, root / "work" / "dpad_stack" / "_heal_pre2", "pre2")
        print("post-heal", obs.get("stack"), obs.get("texts_head")[:14])
        if obs.get("stack") == "dump_dead":
            return 2

    run_live_stack_tests(instance_id=IID, root=root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
