"""Full parent-section census — missing groups first (US NEWS before redoing ABC)."""

from __future__ import annotations

import json
import sqlite3

from .config import ensure_data_layout
from .guide_catalog import (
    PRIORITY_GROUPS,
    _ordered_groups,
    db_path,
    scan,
    write_board,
)


def _groups_with_rows(root) -> dict[str, int]:
    con = sqlite3.connect(str(db_path(root)))
    try:
        rows = con.execute(
            "SELECT group_name, COUNT(*) FROM channels GROUP BY group_name"
        ).fetchall()
        return {str(g): int(n) for g, n in rows if g}
    finally:
        con.close()


def main() -> int:
    root = ensure_data_layout()
    have = _groups_with_rows(root)
    ordered = _ordered_groups(priority_only=False, root=root)
    # Prefer never-seen / thin groups first so US NEWS / Entertainment land ASAP.
    missing = [g for g in ordered if have.get(g, 0) < 3]
    rich = [g for g in ordered if have.get(g, 0) >= 3]
    # Keep PRIORITY missing at the very front.
    pri = [g for g in PRIORITY_GROUPS if g in missing]
    rest_missing = [g for g in missing if g not in pri]
    target = pri + rest_missing + rich
    print(
        json.dumps(
            {
                "have_groups": len(have),
                "have_total_channels": sum(have.values()),
                "queued": len(target),
                "missing_first": target[:20],
                "us_news_in_db": have.get("US NEWS", 0),
            },
            indent=2,
        ),
        flush=True,
    )
    # Fresh state — do not resume the stuck partial.
    state_path = root / "indexes" / "guide_catalog" / "scan_state.json"
    if state_path.is_file():
        state_path.unlink()
    out = scan(
        instance_id="Nougat32",
        root=root,
        groups=target,
        resume=False,
    )
    board = write_board(root)
    print(
        json.dumps(
            {
                "ok": out.get("ok"),
                "scan_id": out.get("scan_id"),
                "groups_done": len(out.get("groups_done") or []),
                "failed_n": len(out.get("failed") or out.get("groups_failed") or []),
                "channel_count": board.get("channel_count"),
                "by_group_top": board.get("by_group") or board.get("top_groups"),
            },
            indent=2,
            default=str,
        )[:4000],
        flush=True,
    )
    return 0 if out.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
