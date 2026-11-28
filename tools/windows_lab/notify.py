"""HUSH ERROR alerts via SendGrid email + Twilio SMS.

Secrets live outside git: C:\\OHushData\\farm\\notify.env (or process env).
Never commit API keys. Rotate any key that was pasted into chat.
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()

# Debounce file so the 1-minute audit tick does not spam.
STATE_NAME = "notify_state.json"
ENV_NAME = "notify.env"

# Events that page a human (stuck / data at risk).
ALERT_EVENTS = {
    "capture_stale": "Stills/audio stopped advancing while session should be live",
    "capture_picture_dead": "Picture spinner/dead while capture still writing — ladder exhausted",
    "capture_dead": "Capture process/lock died mid-take",
    "audit_broken_live": "Audit verdict broken_live / started_no_session",
    "audit_overdue": "Scheduled job past start but never started",
    "guide_open_failed": "Guide search-open failed before record",
    "streamers_down": "Streamers not MainActivity / slate recovery failed",
    "crosstalk": "Multi-instance audio isolation failed",
    "disk_pressure": "Disk free below safe threshold for capture",
    "upload_failed": "GCS Standard upload of audited session failed",
    "shadow_stalled": "Shadow scorer not writing decisions for active tape",
    "label_backlog_critical": "Draft/human backlog critical (optional)",
    "record_off_live_sports": "Live sports window/job due but record is off (booth or schedule)",
    "booth_stale": "Booth hold still active near/past expiry during live sports",
    "fleet_escalate": "Fleet orchestrator exhausted retries — machine/stream still failing",
    # TNF-night class: must email + SMS (never silent bookkeeping).
    "sports_guide_stale": "Sports job guide search_query disagrees with live shortcut",
    "audit_live_window_failed": "Capture job failed while its scheduled window is still open",
    "tnf_hold_lifted_after_fail": "TNF calendar hold lifted — no active TNF job to own the box",
    "booking_no_tape": "Active booking assignment has no advancing stills/audio",
    "dump_circuit_live_sports": "UI dump circuit open during live sports / TNF booking",
    "adb_hang_classified": "ADB hang attributed (device_offline|adb_contended|emulator_wedged|host_ram_starved|uiautomator_hang|unknown)",
    "guide_open_failed_unattributed": "Guide/dump fail without adb_hang_classified receipt — attribution gap",
    "prove_open_failed": "T-30m sports prove-open failed (search/playable card)",
    "sports_shortcut_stale": "TNF/sports shortcut not refreshed for this week's game",
    "booking_pair_broken": "Dual booking: one stream taping, the other blank",
    "booking_wrong_channel": "On-screen identity does not match booked channel",
    "streamers_blocked_overlay": "Streamers crash/error sheet (Unexpected shutdown) — dismiss or relaunch",
    "tape_gap": "Always-record: expected live sessions missing (watchdog streak)",
    "desk_ram_starved_streams": "Free RAM too low for the number of streams the schedule wants — desk survival, retune skipped",
}

# Informational — email only by default, or suppressed unless HUSH_NOTIFY_INFO=1.
INFO_EVENTS = {
    "capture_started": "Scheduled capture started",
    "capture_healthy_complete": "Take finished audit-green",
    "upload_ok": "Audited session landed in GCS Standard",
}

# Soft / noisy alerts — log + todo only. Never email unless HUSH_NOTIFY_SOFT=1
# or force=True. Owner control: we page dead takes, not ADB flakes.
SOFT_ALERT_EVENTS = frozenset(
    {
        "dump_circuit_live_sports",
        "guide_open_failed_unattributed",
        "booth_stale",
        "prove_open_failed",
        "sports_guide_stale",
        "sports_shortcut_stale",
        "booking_wrong_channel",
        "booking_pair_broken",
        "tnf_hold_lifted_after_fail",
    }
)
# adb_hang_classified: soft classes suppressed in _is_false_positive_alert;
# hard classes (device_offline / emulator_wedged / host_ram_starved) still page.

# Soft hang classes — empty fullscreen dumps / ADB contention while capturing.
_SOFT_HANG_CLASSES = frozenset(
    {
        "adb_contended",
        "empty_hierarchy",
        "soft_empty",
        "dump_flake",
        "unknown",
        "uiautomator_hang",
    }
)

# Hard hang classes that may still email (real outage).
_HARD_HANG_CLASSES = frozenset(
    {
        "device_offline",
        "emulator_wedged",
        "host_ram_starved",
    }
)

# booking_no_tape: stills lag under this many seconds is never email-worthy
# while a holder is alive (dual CFB ADB load).
_BOOKING_STALE_EMAIL_FLOOR_S = 600.0


def _is_false_positive_alert(
    event: str,
    *,
    detail: str = "",
    dedupe_key: str | None = None,
) -> str | None:
    """Return a skip reason for known-fake pages, else None.

    Central control: callers cannot bypass this without force=True.
    """
    ev = str(event or "")
    detail_l = str(detail or "").lower()
    key = str(dedupe_key or "")

    if ev == "adb_hang_classified":
        hang = ""
        if ":" in key:
            hang = key.rsplit(":", 1)[-1].strip().lower()
        if hang in _HARD_HANG_CLASSES:
            return None
        for cls in _SOFT_HANG_CLASSES:
            if hang == cls or f"adb_hang_classified:{cls}" in detail_l or f"hang={cls}" in detail_l:
                return f"soft_hang:{cls}"
        if "dump_during_live_capture" in detail_l or "live_lock=streamers_" in detail_l:
            return "hang_during_live_capture"
        # Unknown hang class during sports night — treat soft unless hard.
        if hang and hang not in _HARD_HANG_CLASSES:
            return f"soft_hang:{hang or 'unclassified'}"

    if ev == "dump_circuit_live_sports":
        return "dump_circuit_noise"

    if ev == "booking_no_tape":
        # no_lock during open/start is desk lag, not a dead take — never email.
        if "no_lock" in detail_l or "why=no_lock" in detail_l:
            return "booking_no_lock_soft"
        if (
            "stills_stale:1000000000" in detail_l
            or "no_stills" in detail_l
            or "tape_grace" in detail_l
            or "starting_only" in detail_l
            or "soft_stall" in detail_l
            or "holder_alive=true" in detail_l
            or "holder_alive=none" in detail_l
        ):
            # Alive/unknown holder + lagging stills is dual-capture load.
            if "holder_alive=false" in detail_l or "holder_dead" in detail_l:
                return None
            if "holder_alive=true" in detail_l:
                return "booking_holder_alive"
            return "booking_tape_warmup"
        # Parse stills_stale:114s — suppress until past email floor.
        import re

        m = re.search(r"stills_stale:(\d+(?:\.\d+)?)s", detail_l)
        if m and float(m.group(1)) < float(_BOOKING_STALE_EMAIL_FLOOR_S):
            return f"booking_stale_under_{int(_BOOKING_STALE_EMAIL_FLOOR_S)}s"

    if ev == "booking_wrong_channel":
        return "booking_wrong_channel_soft"

    if ev == "booking_pair_broken":
        # Pair broken while either side is no_lock / warming is desk lag.
        if (
            "soft_stall" in detail_l
            or "tape_grace" in detail_l
            or "no_lock" in detail_l
            or "healthy=0" in detail_l
        ):
            return "booking_pair_soft"

    if ev == "record_off_live_sports":
        # Named job fail while filler/ON_AIR audio already owns the seat — tape not dark.
        if (
            "filler_audio_live" in detail_l
            or "on_air_continue" in detail_l
            or "filler_covering" in detail_l
        ):
            return "filler_audio_live"

    if ev == "audit_overdue":
        if (
            "resource busy" in detail_l
            or "on_air_continue" in detail_l
            or "starting_" in detail_l
            or "filler_covering" in detail_l
        ):
            return "overdue_resource_busy"

    if ev == "audit_live_window_failed":
        if (
            "did not claim lock" in detail_l
            or "still starting_" in detail_l
            or "dump_circuit" in detail_l
            or "dump_dead" in detail_l
            or "start_claim" in detail_l
            or "session_start_already_running" in detail_l
            or "already_capturing" in detail_l
        ):
            return "live_window_start_claim_soft"

    if ev == "guide_open_failed":
        # ADB dump flakes are not failed opens — circuit/contended/empty dump.
        if any(
            t in detail_l
            for t in (
                "dump_circuit_open",
                "dump_dead",
                "dump_circuit",
                "empty_hierarchy",
                "hang=adb_contended",
                "hang=empty_hierarchy",
                "hang=dump_flake",
                "hang=uiautomator_hang",
                "place=dump_dead",
                "place=dump_circuit_open",
                "running_without_real_session",
                "start_timeout",
            )
        ):
            return "guide_open_adb_flake"

    if ev == "prove_open_failed":
        return "prove_open_soft"

    if ev == "booth_stale":
        return "booth_stale_soft"

    if ev in {"sports_guide_stale", "sports_shortcut_stale"}:
        return "sports_guide_soft"

    if ev == "capture_picture_dead":
        # Blue spinner false pages on score bugs / brief buffers.
        if "blue_spinner" in detail_l and "ladder_exhausted" not in detail_l:
            return "spinner_not_exhausted"

    return None



def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def notify_env_path(root: Path | None = None) -> Path:
    return farm_dir(root) / ENV_NAME


def _parse_env_file(path: Path) -> dict[str, str]:
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            loaded[key] = val
    return loaded


def load_notify_env(root: Path | None = None) -> dict[str, str]:
    """Load local env into os.environ (does not override already-set vars).

    Order (later files fill gaps only): repo `.env` → `C:\\OHushData\\farm\\notify.env`.
    """
    repo_env = Path(__file__).resolve().parents[2] / ".env"
    paths = [repo_env, notify_env_path(root)]
    loaded: dict[str, str] = {}
    for path in paths:
        for key, val in _parse_env_file(path).items():
            loaded[key] = val
            if key not in os.environ:
                os.environ[key] = val
    return loaded


def _state_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / STATE_NAME


def _load_state(root: Path | None = None) -> dict[str, Any]:
    path = _state_path(root)
    if not path.is_file():
        return {"sent": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"sent": {}}


def _save_state(state: dict[str, Any], root: Path | None = None) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_utc"] = _now_iso()
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _cooldown_s() -> int:
    try:
        return max(60, int(os.environ.get("HUSH_NOTIFY_COOLDOWN_S") or "1800"))
    except ValueError:
        return 1800


def _once_until_clear() -> bool:
    """Default on: one page per open fault; no 30‑min nag while still broken."""
    return os.environ.get("HUSH_NOTIFY_ONCE", "1").strip().lower() not in ("0", "false", "no")


def _state_key(event: str, key: str) -> str:
    return f"{event}:{key}"


def _should_send(event: str, key: str, root: Path | None = None) -> bool:
    state = _load_state(root)
    sent = state.setdefault("sent", {})
    row = sent.get(_state_key(event, key)) or {}
    if _once_until_clear():
        # Stay quiet until audit clears this fault (open → False).
        if row.get("open"):
            return False
        return True
    last = float(row.get("ts") or 0)
    if time.time() - last < _cooldown_s():
        return False
    return True


def _mark_sent(event: str, key: str, root: Path | None = None) -> None:
    state = _load_state(root)
    sent = state.setdefault("sent", {})
    sent[_state_key(event, key)] = {
        "ts": time.time(),
        "utc": _now_iso(),
        "open": True,
    }
    _save_state(state, root)


def clear_alert(event: str, key: str, root: Path | None = None) -> bool:
    """Mark an alert cleared so a future recurrence can page again."""
    state = _load_state(root)
    sent = state.setdefault("sent", {})
    sk = _state_key(event, key)
    row = sent.get(sk)
    if not row:
        return False
    if not row.get("open"):
        return False
    row["open"] = False
    row["cleared_utc"] = _now_iso()
    sent[sk] = row
    _save_state(state, root)
    return True


def clear_alerts_except(
    active: set[tuple[str, str]],
    root: Path | None = None,
) -> list[str]:
    """Clear any open alert not in this audit's active (event, key) set."""
    state = _load_state(root)
    sent = state.setdefault("sent", {})
    cleared: list[str] = []
    for sk, row in list(sent.items()):
        if not isinstance(row, dict) or not row.get("open"):
            continue
        if ":" not in sk:
            continue
        event, _, key = sk.partition(":")
        if (event, key) in active:
            continue
        row["open"] = False
        row["cleared_utc"] = _now_iso()
        sent[sk] = row
        cleared.append(sk)
    if cleared:
        _save_state(state, root)
    return cleared


def _hush_brand_text(text: str) -> str:
    """Strip company branding from alert title/body (From address may still be *@benchmark.care)."""
    import re

    out = text or ""
    # Redact emails on the old domain first so they never appear in copy.
    out = re.sub(r"(?i)\b[\w.+-]+@benchmark\.care\b", "[redacted]", out)
    out = re.sub(r"(?i)\bbenchmark(?:\.care)?\b", "HUSH", out)
    out = re.sub(r"(?i)\s*\(not\s+HUSH\)\s*", " ", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def _send_email(subject: str, body: str) -> dict[str, Any]:
    api_key = os.environ.get("SENDGRID_API_KEY") or ""
    # From may be a verified *@benchmark.care address — that is fine.
    # Never put "Benchmark" in subject, body, or From display name.
    from_email = (
        os.environ.get("SENDGRID_FROM_EMAIL_HUSH")
        or os.environ.get("HUSH_FROM_EMAIL")
        or os.environ.get("SENDGRID_FROM_EMAIL")
        or ""
    ).strip()
    from_name = (os.environ.get("SENDGRID_FROM_NAME") or "HUSH").strip() or "HUSH"
    if "benchmark" in from_name.lower():
        from_name = "HUSH"
    reply_to = (
        os.environ.get("SENDGRID_REPLY_TO")
        or os.environ.get("HUSH_ALERT_EMAIL")
        or from_email
    )
    to_email = os.environ.get("HUSH_ALERT_EMAIL") or ""
    if not api_key or not from_email or not to_email:
        return {"ok": False, "channel": "email", "error": "email not configured"}
    clean_subject = _hush_brand_text(subject)
    clean_body = _hush_brand_text(body)
    payload = {
        "personalizations": [{"to": [{"email": to_email}]}],
        "from": {"email": from_email, "name": from_name},
        "reply_to": {"email": reply_to, "name": "HUSH"},
        "subject": clean_subject,
        "content": [{"type": "text/plain", "value": clean_body}],
        "categories": ["hush-error"],
    }
    req = urllib.request.Request(
        "https://api.sendgrid.com/v3/mail/send",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20, context=_ssl_context()) as resp:
            return {"ok": 200 <= resp.status < 300, "channel": "email", "status": resp.status}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        return {"ok": False, "channel": "email", "error": f"HTTP {exc.code}", "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "channel": "email", "error": str(exc)}


def _send_sms(text: str) -> dict[str, Any]:
    sid = os.environ.get("TWILIO_ACCOUNT_SID") or ""
    token = os.environ.get("TWILIO_AUTH_TOKEN") or ""
    from_phone = os.environ.get("TWILIO_FROM") or os.environ.get("TWILIO_PHONE_NUMBER") or ""
    to_phone = os.environ.get("HUSH_ALERT_SMS") or ""
    if not sid or not token or not from_phone or not to_phone:
        return {"ok": False, "channel": "sms", "error": "sms not configured"}
    # Twilio REST: application/x-www-form-urlencoded
    import base64
    from urllib.parse import urlencode

    body = _hush_brand_text(text)[:1500]
    data = urlencode({"From": from_phone, "To": to_phone, "Body": body}).encode("utf-8")
    auth = base64.b64encode(f"{sid}:{token}".encode("ascii")).decode("ascii")
    req = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        data=data,
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20, context=_ssl_context()) as resp:
            return {"ok": 200 <= resp.status < 300, "channel": "sms", "status": resp.status}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        return {"ok": False, "channel": "sms", "error": f"HTTP {exc.code}", "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "channel": "sms", "error": str(exc)}


def notify(
    event: str,
    *,
    detail: str = "",
    dedupe_key: str | None = None,
    force: bool = False,
    channels: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Send HUSH ERROR (or info) notification.

    channels: "email,sms" | "email" | "sms" | "auto"
      auto = email+sms for ALERT_EVENTS, email-only for INFO unless HUSH_NOTIFY_INFO=1
      ``HUSH_NOTIFY_CHANNELS`` (e.g. ``email``) overrides when ``channels`` is auto/None.
      ``HUSH_NOTIFY_SMS=0`` kills SMS globally (owner preference: email only).
    """
    load_notify_env(root)
    key = dedupe_key or event
    is_alert = event in ALERT_EVENTS
    is_info = event in INFO_EVENTS
    if not is_alert and not is_info:
        # Unknown events treated as alerts so we never swallow a new failure class.
        is_alert = True

    if is_info and os.environ.get("HUSH_NOTIFY_INFO", "0") not in ("1", "true", "yes"):
        return {"ok": True, "skipped": True, "reason": "info_suppressed", "event": event}

    # Soft alert class — never email unless HUSH_NOTIFY_SOFT=1 or force.
    soft_enabled = os.environ.get("HUSH_NOTIFY_SOFT", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if not force and is_alert and event in SOFT_ALERT_EVENTS and not soft_enabled:
        try:
            from .farm_ops import emit

            emit(
                "notify_suppressed",
                detail="soft_alert_class",
                job_id=key if key != event else None,
                ok=True,
                extra={"event": event, "key": key, "why": "soft_alert_class"},
                root=root,
            )
        except Exception:  # noqa: BLE001
            pass
        # Still ingest todos so the desk board sees them.
        try:
            from .open_model_todos import ingest_hush

            ingest_hush(event, key=key, detail=detail, source="hush_notify_soft", root=root)
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "skipped": True,
            "reason": "soft_alert_class",
            "event": event,
            "key": key,
        }

    # Hard gate: never email known false positives (unless force=True for tests).
    if not force and is_alert:
        fake = _is_false_positive_alert(event, detail=detail, dedupe_key=key)
        if fake:
            try:
                from .farm_ops import emit

                emit(
                    "notify_suppressed",
                    detail=f"false_positive:{fake}",
                    job_id=key if key != event else None,
                    ok=True,
                    extra={"event": event, "key": key, "why": fake},
                    root=root,
                )
            except Exception:  # noqa: BLE001
                pass
            return {
                "ok": True,
                "skipped": True,
                "reason": f"false_positive:{fake}",
                "event": event,
                "key": key,
            }

    # Always queue alerts for the open-model todo list (even when SMS is on cooldown).
    todo_row = None
    if is_alert:
        try:
            from .open_model_todos import ingest_hush

            todo_row = ingest_hush(
                event,
                key=key,
                detail=detail,
                source="hush_notify",
                root=root,
            )
        except Exception as exc:  # noqa: BLE001
            todo_row = {"ok": False, "error": str(exc)}

    if not force and not _should_send(event, key, root):
        reason = "open_until_clear" if _once_until_clear() else "cooldown"
        try:
            from .farm_ops import emit

            emit(
                "notify_suppressed",
                detail=reason,
                job_id=key if key != event else None,
                ok=True,
                extra={"event": event, "key": key},
                root=root,
            )
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "skipped": True,
            "reason": reason,
            "event": event,
            "key": key,
            "todo": todo_row,
        }

    why = ALERT_EVENTS.get(event) or INFO_EVENTS.get(event) or event
    subject = f"HUSH ERROR: {event}" if is_alert else f"HUSH: {event}"
    clean_detail = _hush_brand_text(detail.strip())
    body = (
        f"{subject}\n\n"
        f"{why}\n\n"
        f"{clean_detail}\n\n"
        f"— HUSH lab alert\n"
        f"utc={_now_iso()}\n"
        f"event={event}\n"
        f"key={key}\n"
    )
    sms_text = (
        f"HUSH ERROR {event}: {clean_detail[:200]}"
        if is_alert
        else f"HUSH {event}: {clean_detail[:200]}"
    )

    env_ch = (os.environ.get("HUSH_NOTIFY_CHANNELS") or "").strip().lower()
    ch = (channels or env_ch or "auto").lower()
    # Global SMS kill-switch — email only unless explicitly re-enabled.
    sms_enabled = os.environ.get("HUSH_NOTIFY_SMS", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    want_email = ch in ("auto", "email", "email,sms", "sms,email", "both")
    want_sms = sms_enabled and (
        ch in ("sms", "email,sms", "sms,email", "both") or (ch == "auto" and is_alert)
    )
    # HUSH_NOTIFY_CHANNELS=email → never SMS even if caller passed email,sms.
    if env_ch == "email":
        want_sms = False
        want_email = True
    # Temporary owner switch. Applies even to force=True and channels="email".
    email_enabled = os.environ.get("HUSH_NOTIFY_EMAIL", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    if not email_enabled:
        want_email = False

    results: list[dict[str, Any]] = []
    if want_email:
        results.append(_send_email(subject, body))
    elif not email_enabled:
        results.append(
            {"ok": True, "channel": "email", "skipped": True, "reason": "email_disabled"}
        )
    if want_sms:
        results.append(_send_sms(sms_text))
    elif not sms_enabled or env_ch == "email":
        results.append({"ok": True, "channel": "sms", "skipped": True, "reason": "sms_disabled"})

    ok_any = any(r.get("ok") for r in results) if results else False
    if ok_any:
        _mark_sent(event, key, root)

    # Append to local log (no secrets)
    log_dir = ensure_data_layout(root) / "work" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "hush_notify.log").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"utc": _now_iso(), "event": event, "key": key, "results": results}) + "\n")

    try:
        from .farm_ops import emit

        emit(
            "notify_sent" if ok_any else "notify_failed",
            detail=event,
            job_id=key if key != event else None,
            ok=ok_any,
            extra={
                "event": event,
                "key": key,
                "channels": [
                    {"channel": r.get("channel") or r.get("via"), "ok": r.get("ok")}
                    for r in results
                    if isinstance(r, dict)
                ],
            },
            root=root,
        )
    except Exception:  # noqa: BLE001
        pass

    return {"ok": ok_any, "event": event, "key": key, "results": results, "todo": todo_row}


def _stale_page_after() -> int:
    """Consecutive stale audits required before SMS (ADB segment gaps are 1–2 ticks)."""
    try:
        return max(1, int(os.environ.get("HUSH_NOTIFY_STALE_STREAK") or "3"))
    except ValueError:
        return 3


def _overdue_page_after() -> int:
    """Consecutive overdue audits before SMS (guide open often needs a few minutes)."""
    try:
        return max(1, int(os.environ.get("HUSH_NOTIFY_OVERDUE_STREAK") or "5"))
    except ValueError:
        return 5


def _starting_same_job(job: dict[str, Any]) -> bool:
    """True when run-due still holds starting_{job} with a live (or unknown) holder."""
    jid = str(job.get("job_id") or "")
    lock = job.get("lock") or {}
    sid = str(lock.get("session_id") or "")
    if not jid or sid != f"starting_{jid}":
        return False
    try:
        from .locks import _pid_alive

        alive = _pid_alive(lock.get("holder_pid"))
    except Exception:  # noqa: BLE001
        alive = None
    # Dead holder → orphaned start lock → real overdue. Live/unknown → still starting.
    return alive is not False


def alert_event_for_job(job: dict[str, Any]) -> str | None:
    """Return the human-page event for this audit row, or None if still machine-healable."""
    verdict = str(job.get("verdict") or "")
    recover = job.get("recover") or {}
    recover_done = bool(recover.get("attempted")) or bool(recover.get("skipped"))
    streak = int(job.get("verdict_streak") or 0)
    ladder_exhausted = bool(recover.get("ladder_exhausted"))
    ladder_continue = bool(recover.get("ladder_continue"))

    if verdict == "starting":
        return None
    # Failed / live_window_failed inside an open take window is a real outage
    # (TNF night: streak 78 with zero SMS). Page immediately.
    if verdict in {"failed", "live_window_failed"}:
        try:
            from .live_capture_guards import job_in_capture_window

            # Page only while the take window is still open — never after kickoff+minutes+grace.
            if job_in_capture_window(job) or verdict == "live_window_failed":
                if verdict == "live_window_failed" and not job_in_capture_window(job):
                    return None
                err = " ".join(str(x) for x in (job.get("issues") or []))
                err_l = err.lower()
                # Start-claim / dump thrash — soft (tape_gap pages real darkness).
                if (
                    "did not claim lock" in err_l
                    or "still starting_" in err_l
                    or "dump_circuit" in err_l
                    or "dump_dead" in err_l
                    or "start_claim" in err_l
                ):
                    return None
                if "guide" in err_l or "search" in err_l or "ranked" in err_l:
                    return "guide_open_failed"
                return "audit_live_window_failed"
        except Exception:
            return None
    if verdict == "overdue":
        # Actively starting this job, or only a couple of ticks late → quiet.
        if _starting_same_job(job):
            return None
        if streak < _overdue_page_after():
            return None
        issues_l = " ".join(str(x) for x in (job.get("issues") or [])).lower()
        # Seat already owned — not a missing start (even when instance_id is null).
        if (
            "resource busy" in issues_l
            or "on_air_continue" in issues_l
            or "on_air" in issues_l
            or "starting_" in issues_l
        ):
            return None
        # ON_AIR / live take already owns this instance — not a missing start.
        try:
            from .locks import get_lock
            from .farm_loop import lock_audio_still_capturing

            iid = str(job.get("instance_id") or "")
            lock = job.get("lock") if isinstance(job.get("lock"), dict) else None
            if not lock and iid:
                lock = get_lock("streamers", iid)
            if not lock and not iid:
                # Dual seats: any capturing streamers lock means always-record owns farm.
                try:
                    from .instances import list_instances

                    for inst in list_instances() or []:
                        if inst.get("enabled") is False:
                            continue
                        cand = get_lock(
                            "streamers",
                            str(inst.get("id") or ""),
                        )
                        if not cand:
                            continue
                        if lock_audio_still_capturing(cand).get("capturing"):
                            return None
                        sid = str(cand.get("session_id") or "")
                        if sid.startswith("starting_") or "ON_AIR" in sid.upper():
                            return None
                except Exception:
                    pass
            if lock:
                sid = str(lock.get("session_id") or "")
                if sid.startswith("starting_") or "ON_AIR" in sid.upper():
                    return None
                if lock_audio_still_capturing(lock).get("capturing"):
                    return None
        except Exception:
            pass
        return "audit_overdue"
    if (
        verdict == "picture_dead_live"
        and job.get("pid_alive") is True
        and ladder_exhausted
        and streak >= _stale_page_after()
    ):
        return "capture_picture_dead"
    if (
        verdict == "stale_live"
        and job.get("pid_alive") is True
        and recover_done
        and not ladder_continue
        and streak >= _stale_page_after()
    ):
        return "capture_stale"
    if (
        verdict in ("broken_live", "started_no_session")
        and job.get("pid_alive") is True
        and recover_done
        and streak >= 2
    ):
        return "audit_broken_live"
    return None


def _bump_verdict_streak(jid: str, verdict: str, root: Path | None = None) -> int:
    state = _load_state(root)
    streaks = state.setdefault("streaks", {})
    row = streaks.get(jid) or {}
    if row.get("verdict") == verdict:
        n = int(row.get("n") or 0) + 1
    else:
        n = 1
    streaks[jid] = {"verdict": verdict, "n": n, "utc": _now_iso()}
    _save_state(state, root)
    return n


def _read_verdict_streak(jid: str, verdict: str, root: Path | None = None) -> int:
    state = _load_state(root)
    row = (state.get("streaks") or {}).get(jid) or {}
    if row.get("verdict") != verdict:
        return 0
    return int(row.get("n") or 0)


def notify_from_audit(report: dict[str, Any], root: Path | None = None) -> list[dict[str, Any]]:
    """Page only faults that still need a human after audit remediation.

    Dead/finished takes are auto-closed in ``schedule_audit.remediate_started_jobs``
    and must not SMS. ``stale_live`` pages only when our capture pid is still alive
    (real hung take), not when a recycled Windows PID fooled a bare alive check.
    """
    out: list[dict[str, Any]] = []
    # Keep open alerts for jobs still in attention so a 1-tick healthy flicker
    # cannot clear+repage the same fault.
    protect: set[tuple[str, str]] = set()
    # This audit does not own watchdog or desk-RAM pages. A healthy job tick
    # must not clear tape_gap and cause the next dark minute to mail again.
    try:
        sent = _load_state(root).get("sent") or {}
        for sk, row in sent.items():
            if not isinstance(row, dict) or not row.get("open") or ":" not in str(sk):
                continue
            event, _, key = str(sk).partition(":")
            if event in {
                "tape_gap",
                "desk_ram_starved_streams",
                "desk_ram_windows_reboot",
            }:
                protect.add((event, key))
    except Exception:
        pass
    for job in report.get("jobs") or []:
        verdict = str(job.get("verdict") or "")
        jid = str(job.get("job_id") or "")
        label = str(job.get("label") or job.get("channel_id") or jid)
        issues = "; ".join(job.get("issues") or []) or verdict
        tape = job.get("tape") or {}
        detail = (
            f"{label} job={jid} verdict={verdict} "
            f"stills={tape.get('still_count')} audio_s={tape.get('audio_seconds')} {issues}"
        )

        # Prefer streak stamped by audit_schedule; fall back to state file.
        streak = int(job.get("verdict_streak") or 0)
        if not streak and jid:
            streak = _read_verdict_streak(jid, verdict, root=root)
            job = {**job, "verdict_streak": streak}
        event = alert_event_for_job(job)
        if verdict == "healthy_complete":
            out.append(
                notify("capture_healthy_complete", detail=detail, dedupe_key=jid, root=root)
            )
        # starting / early overdue / ladder still climbing: quiet
        # live_window_failed / in-window failed → alert_event_for_job pages (TNF night).

        # Protect only faults that are already page-worthy so transitional
        # overdue/starting rows do not pin a false open SMS forever.
        if jid and event:
            protect.add((event, jid))
            out.append(notify(event, detail=detail, dedupe_key=jid, root=root))
        elif jid and verdict in {
            "stale_live",
            "picture_dead_live",
            "broken_live",
            "started_no_session",
            "dead",
            "live_window_failed",
            "failed",
        }:
            # Still broken this tick but under streak — keep open alert from clearing.
            protect.add(("audit_overdue", jid))
            protect.add(("capture_stale", jid))
            protect.add(("capture_picture_dead", jid))
            protect.add(("audit_broken_live", jid))
            protect.add(("guide_open_failed", jid))
            protect.add(("audit_live_window_failed", jid))

    cleared = clear_alerts_except(protect, root=root)
    if cleared:
        out.append({"ok": True, "cleared": cleared})
    return out


def write_env_template(root: Path | None = None) -> Path:
    path = notify_env_path(root)
    if path.is_file():
        return path
    path.write_text(
        "\n".join(
            [
                "# HUSH notify — KEEP OUT OF GIT (lives under OHushData)",
                "# From may be a verified *@benchmark.care address; subject/body never say Benchmark.",
                "SENDGRID_API_KEY=",
                "SENDGRID_FROM_EMAIL_HUSH=",
                "SENDGRID_FROM_EMAIL=",
                "SENDGRID_FROM_NAME=HUSH",
                "SENDGRID_REPLY_TO=",
                "HUSH_ALERT_EMAIL=",
                "TWILIO_ACCOUNT_SID=",
                "TWILIO_AUTH_TOKEN=",
                "TWILIO_FROM=",
                "HUSH_ALERT_SMS=",
                "# email only (no SMS). Set HUSH_NOTIFY_SMS=1 to re-enable texts.",
                "HUSH_NOTIFY_CHANNELS=email",
                "HUSH_NOTIFY_SMS=0",
                "# 1 = page once per open fault (default). 0 = re-page every HUSH_NOTIFY_COOLDOWN_S.",
                "HUSH_NOTIFY_ONCE=1",
                "HUSH_NOTIFY_COOLDOWN_S=1800",
                "HUSH_NOTIFY_INFO=0",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="HUSH ERROR notify")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("events", help="List alert/info event ids")
    t = sub.add_parser("test", help="Send a test HUSH ERROR")
    t.add_argument("--event", default="capture_stale")
    t.add_argument("--detail", default="manual test from notify CLI")
    t.add_argument("--force", action="store_true")
    t.add_argument("--channels", default="auto")
    smoke = sub.add_parser(
        "smoke-live-guards",
        help="Force email+SMS for TNF-night alert events (deploy check)",
    )
    smoke.add_argument(
        "--events",
        default="guide_open_failed,booking_no_tape,prove_open_failed",
        help="Comma-separated ALERT_EVENTS to force-send",
    )
    sub.add_parser("template", help="Write notify.env template under OHushData/farm")
    args = p.parse_args(argv)
    if args.cmd == "events":
        print(json.dumps({"alert": ALERT_EVENTS, "info": INFO_EVENTS}, indent=2))
        return 0
    if args.cmd == "template":
        path = write_env_template()
        print(json.dumps({"ok": True, "path": str(path)}, indent=2))
        return 0
    if args.cmd == "test":
        load_notify_env()
        print(json.dumps(notify(args.event, detail=args.detail, force=args.force, channels=args.channels), indent=2))
        return 0
    if args.cmd == "smoke-live-guards":
        load_notify_env()
        rows = []
        for ev in [e.strip() for e in str(args.events).split(",") if e.strip()]:
            rows.append(
                notify(
                    ev,
                    detail=(
                        f"DEPLOY SMOKE — ignore. Wired after TNF night. event={ev}. "
                        f"If you got this email+SMS, live-capture guards can page."
                    ),
                    dedupe_key=f"smoke:{ev}",
                    force=True,
                    channels="email",
                )
            )
        ok = all(r.get("ok") or r.get("skipped") for r in rows)
        print(json.dumps({"ok": ok, "results": rows}, indent=2))
        return 0 if ok else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
