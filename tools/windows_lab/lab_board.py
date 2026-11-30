"""The label board record in Firestore.

The lab writes ``lab_board/current`` when the overnight board is refreshed.
ohush.co /dashboard reads that document. The files stay on this PC; the
record is the counts, the last tick, and the tape being labeled.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

COLLECTION = "lab_board"
DOCUMENT = "current"


def _live_job(label_dir: Path) -> dict[str, Any]:
    path = label_dir / "audit" / "LAB_STATUS.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    job = data.get("job") if isinstance(data, dict) else None
    if not isinstance(job, dict):
        return {}
    keep = (
        "phase",
        "session",
        "session_i",
        "session_of",
        "hop_i",
        "hop_of",
        "pct",
        "updated_utc",
        "model",
        "workers",
    )
    out = {key: job.get(key) for key in keep if job.get(key) is not None}
    return out


def board_document(board: dict[str, Any], *, live_job: dict[str, Any] | None = None) -> dict[str, Any]:
    """Counts the dashboard shows. Local paths stay out of the record."""
    cov = board.get("coverage") if isinstance(board.get("coverage"), dict) else {}
    cap = board.get("capacity") if isinstance(board.get("capacity"), dict) else {}
    last = board.get("last_tick") if isinstance(board.get("last_tick"), dict) else {}
    sessions = last.get("sessions") if isinstance(last.get("sessions"), list) else []
    prepared = int(cov.get("prepared_sessions") or 0)
    done = int(cov.get("with_hops") or 0)
    waiting = int(cov.get("missing_hops") or 0)
    return {
        "ok": True,
        "updated_utc": board.get("updated_utc"),
        "day_et": board.get("day_et"),
        "pile": {
            "prepared": prepared,
            "done": done,
            "waiting": waiting,
        },
        "last_tick": {
            "utc": last.get("utc"),
            "mode": last.get("mode"),
            "sessions_n": last.get("sessions_n"),
            "sessions": [str(item) for item in sessions[:4]],
        },
        "ticks_today": board.get("ticks_today"),
        "backlog_sessions": cap.get("backlog_sessions"),
        "capacity_plain": cap.get("plain"),
        "live_job": live_job or {},
    }


def publish_lab_board(
    root: Path | None = None,
    *,
    board: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the current pile to Firestore. A failed write leaves the local board as it was."""
    from .coverage_farm import farm_label_dir
    from .fleet_cloud import firestore_client

    label = farm_label_dir(root)
    if board is None:
        path = label / "overnight_verdict.json"
        if not path.is_file():
            return {"ok": False, "error": "missing overnight_verdict.json"}
        try:
            board = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"ok": False, "error": "bad overnight_verdict.json"}
    if not isinstance(board, dict):
        return {"ok": False, "error": "board_not_object"}
    doc = board_document(board, live_job=_live_job(label))
    try:
        db = firestore_client(root)
        db.collection(COLLECTION).document(DOCUMENT).set(doc)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "document": doc}
    return {"ok": True, "path": f"{COLLECTION}/{DOCUMENT}", "document": doc}


def main(argv: list[str] | None = None) -> int:
    import json as _json

    out = publish_lab_board()
    print(_json.dumps({k: v for k, v in out.items() if k != "document"}, indent=2, default=str))
    if out.get("document"):
        pile = (out.get("document") or {}).get("pile")
        print(_json.dumps(pile, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
