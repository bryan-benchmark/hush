"""Always-record policy — tape 24/7 except the Lab label window.

Pattern (locked):
  • Outside 02:00–06:00 ET → must record
  • Inside 02:00–06:00 ET → label (do_record=false), unless live sports preempt
  • Leaving that pattern (pause / booth / record-off exception) requires the
    owner password

Password sources (first non-empty wins):
  1. env ``OHUSH_RECORD_POLICY_PASSWORD``
  2. file ``C:\\OHushData\\farm\\record_policy_password.txt``
  3. env ``OHUSH_FARM_CODE`` / ``OHUSH_PHONE_CODE`` (same farm code)

Exception file: ``indexes/record_policy_exception.json``
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import ensure_data_layout, farm_dir
from .coverage_farm import indexes_dir

ET = ZoneInfo("America/New_York")
EXCEPTION_NAME = "record_policy_exception.json"
PASSWORD_FILE = "record_policy_password.txt"
AUDIT_NAME = "record_policy_audit.jsonl"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def exception_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / EXCEPTION_NAME


def audit_path(root: Path | None = None) -> Path:
    return indexes_dir(ensure_data_layout(root)) / AUDIT_NAME


def password_file_path(root: Path | None = None) -> Path:
    return farm_dir(ensure_data_layout(root)) / PASSWORD_FILE


def _configured_password(root: Path | None = None) -> str:
    for key in ("OHUSH_RECORD_POLICY_PASSWORD", "OHUSH_FARM_CODE", "OHUSH_PHONE_CODE"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    path = password_file_path(root)
    if path.is_file():
        try:
            return path.read_text(encoding="utf-8").strip().splitlines()[0].strip()
        except OSError:
            return ""
    return ""


def password_configured(root: Path | None = None) -> bool:
    return bool(_configured_password(root))


def verify_password(password: str | None, *, root: Path | None = None) -> bool:
    expected = _configured_password(root)
    if not expected:
        return False
    got = (password or "").strip()
    if not got:
        return False
    return hashlib.sha256(got.encode("utf-8")).digest() == hashlib.sha256(
        expected.encode("utf-8")
    ).digest()


def _append_audit(row: dict[str, Any], *, root: Path | None = None) -> None:
    path = audit_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"utc": _now_iso(), **row}, default=str) + "\n")


def _parse_utc(raw: Any) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def load_exception(root: Path | None = None) -> dict[str, Any] | None:
    path = exception_path(root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or not raw.get("active"):
        return None
    until = _parse_utc(raw.get("until_utc"))
    if until is not None and _now_utc() >= until:
        try:
            path.unlink()
        except OSError:
            pass
        _append_audit(
            {"event": "exception_expired", "until_utc": until.isoformat(), "why": raw.get("why")},
            root=root,
        )
        return None
    return raw


def clear_exception(*, root: Path | None = None, why: str = "cleared") -> dict[str, Any]:
    path = exception_path(root)
    existed = path.is_file()
    if existed:
        try:
            path.unlink()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
    _append_audit({"event": "exception_cleared", "why": why, "existed": existed}, root=root)
    return {"ok": True, "cleared": existed, "path": str(path)}


def set_record_off_exception(
    *,
    password: str,
    why: str,
    until_utc: str | None = None,
    ttl_minutes: int | None = None,
    set_by: str = "owner",
    root: Path | None = None,
) -> dict[str, Any]:
    """Password-gated escape: allow want_record=false outside the label window."""
    root = ensure_data_layout(root)
    if not password_configured(root):
        return {
            "ok": False,
            "error": "password_not_configured",
            "detail": (
                "Set OHUSH_RECORD_POLICY_PASSWORD or write "
                f"{password_file_path(root)}"
            ),
        }
    if not verify_password(password, root=root):
        _append_audit(
            {"event": "exception_denied", "why": why, "set_by": set_by},
            root=root,
        )
        return {"ok": False, "error": "bad_password"}
    until = _parse_utc(until_utc)
    if until is None and ttl_minutes is not None:
        until = _now_utc().replace(microsecond=0) + timedelta(
            minutes=max(1, int(ttl_minutes))
        )
    payload = {
        "active": True,
        "kind": "record_off",
        "why": (why or "password_exception").strip()[:200],
        "set_by": set_by,
        "set_utc": _now_iso(),
        "until_utc": until.isoformat() if until else None,
        "lesson": (
            "Always-record pattern escaped with password. "
            "Clear with record_policy clear-exception or delete "
            f"{EXCEPTION_NAME}."
        ),
    }
    path = exception_path(root)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _append_audit(
        {
            "event": "exception_set",
            "why": payload["why"],
            "set_by": set_by,
            "until_utc": payload.get("until_utc"),
        },
        root=root,
    )
    return {"ok": True, "path": str(path), "exception": payload}


def evaluate_record_policy(
    now: datetime | None = None,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Return whether the Lab must be taping right now.

    ``must_record`` is True outside the label window, unless a password
    exception is active. Inside the label window it is False unless live
    sports preempt (handled by schedule_window; this flag stays False so
    label RAM still wins unless schedule preempts separately).
    """
    from .fleet_daypart import in_label_window, label_window_hours

    root = ensure_data_layout(root)
    local = (now or datetime.now(ET)).astimezone(ET)
    start_h, end_h = label_window_hours(root)
    label = in_label_window(local, root=root)
    exc = load_exception(root)
    out: dict[str, Any] = {
        "ok": True,
        "local_et": local.isoformat(),
        "label_window": label,
        "label_start_hour_et": start_h,
        "label_end_hour_et": end_h,
        "exception": exc,
        "password_configured": password_configured(root),
        "pattern": f"record 24/7 except {start_h:02d}:00–{end_h:02d}:00 ET label",
    }
    if label:
        out["must_record"] = False
        out["want_record"] = False
        out["why"] = (
            f"{start_h:02d}:00–{end_h:02d}:00 ET label window — captures off for RAM"
        )
        return out
    if exc and str(exc.get("kind") or "") == "record_off":
        out["must_record"] = False
        out["want_record"] = False
        out["why"] = f"password_exception:{exc.get('why') or 'record_off'}"
        return out
    out["must_record"] = True
    out["want_record"] = True
    out["why"] = "always_record_outside_label_window"
    return out


def require_password_for_record_off(
    password: str | None,
    *,
    why: str,
    set_by: str = "owner",
    root: Path | None = None,
) -> dict[str, Any]:
    """Gate used by capture_pause / booth — must pass before record-off."""
    pol = evaluate_record_policy(root=root)
    if not pol.get("must_record"):
        # Already in label window or exception — pause is redundant but allowed.
        return {"ok": True, "skipped": True, "why": pol.get("why"), "policy": pol}
    return set_record_off_exception(
        password=str(password or ""),
        why=why,
        set_by=set_by,
        root=root,
    )


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Always-record policy (password to escape)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show must_record / exception / label window")
    ex = sub.add_parser("allow-record-off", help="Password-gated escape from always-record")
    ex.add_argument("--password", required=True)
    ex.add_argument("--why", required=True)
    ex.add_argument("--ttl-minutes", type=int, default=None)
    ex.add_argument("--until", dest="until_utc", default="")
    ex.add_argument("--set-by", default="owner")
    sub.add_parser("clear-exception", help="Clear password exception")
    args = p.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(evaluate_record_policy(), indent=2, default=str))
        return 0
    if args.cmd == "clear-exception":
        print(json.dumps(clear_exception(), indent=2))
        return 0
    if args.cmd == "allow-record-off":
        out = set_record_off_exception(
            password=args.password,
            why=args.why,
            until_utc=str(args.until_utc or "") or None,
            ttl_minutes=args.ttl_minutes,
            set_by=args.set_by,
        )
        print(json.dumps(out, indent=2, default=str))
        return 0 if out.get("ok") else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
