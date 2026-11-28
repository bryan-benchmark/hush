"""Core OHush Scheduled Tasks helper (no Task Scheduler mutation required)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.windows_lab.ohush_tasks import CORE_TASKS


def test_core_task_names():
    assert "OHushDeskOrchestrator" in CORE_TASKS
    assert "OHushCaptureFarmRunDue" in CORE_TASKS
    assert "OHushFarmLoop" in CORE_TASKS
