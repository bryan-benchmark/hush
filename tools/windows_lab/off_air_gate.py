"""Refuse capture when Streamers is on an off-air / EPG placeholder slate.

Contract: a take is only valid when the picture is on-air for the intended
channel. Channel booking alone is not enough.

Atomic farm_run events:
  ``off_air_probe`` · ``off_air_refuse`` · ``open_receipt`` · ``open_receipt_missing``
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

# UI / slate copy that means "not a live linear feed".
OFF_AIR_FRAGMENTS = (
    "check epg",
    "check the epg",
    "next scheduled event",
    "no scheduled event",
    "no event available",
    "no events available",
    "event not available",
    "no live event",
    "not currently available",
    "stream offline",
    "event stream will be online",
    "event stream",
    "code 404",
    "error 404",
)

# Named linears must have a recent successful open before ON_AIR punch.
NAMED_LINEAR_CHANNELS = frozenset(
    {
        "ESPN_US",
        "ESPN2_US",
        "FOX_NEWS_US",
        "CNN_US",
        "TNT_US",
        "FOX_LOCAL_FLAGSHIP",
        "CBS_LOCAL_FLAGSHIP",
        "NBC_LOCAL_FLAGSHIP",
        "ABC_LOCAL_FLAGSHIP",
    }
)

# May start without a named open receipt (still subject to off-air slate refuse).
OPEN_RECEIPT_EXEMPT = frozenset(
    {
        "ON_AIR_CONTINUE",
        "ON_AIR",
    }
)

OPEN_RECEIPT_MAX_AGE_S = float(os.environ.get("OHUSH_OPEN_RECEIPT_MAX_AGE_S") or 180.0)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(
    event: str,
    *,
    instance_id: str | None = None,
    ok: bool | None = None,
    detail: str = "",
    extra: dict[str, Any] | None = None,
    root: Path | None = None,
) -> None:
    try:
        from .farm_ops import emit

        emit(
            event,
            detail=detail or event,
            instance_id=instance_id,
            ok=ok,
            extra=extra,
            root=root,
        )
    except Exception:  # noqa: BLE001
        pass


def _receipts_path(root: Path) -> Path:
    return root / "indexes" / "last_open_receipts.json"


def load_open_receipts(root: Path | None = None) -> dict[str, Any]:
    root = ensure_data_layout(root)
    path = _receipts_path(root)
    if not path.is_file():
        return {"instances": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"instances": {}}
    data.setdefault("instances", {})
    return data


def record_open_receipt(
    instance_id: str,
    *,
    channel_id: str,
    ok: bool,
    place: str | None = None,
    selected_title: str | None = None,
    error: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Stamp last open attempt so orphan ON_AIR cannot fake a channel label."""
    root = ensure_data_layout(root)
    data = load_open_receipts(root)
    row = {
        "instance_id": instance_id,
        "channel_id": str(channel_id or ""),
        "ok": bool(ok),
        "place": place,
        "selected_title": selected_title,
        "error": error,
        "utc": _now_iso(),
        "unix": time.time(),
    }
    data.setdefault("instances", {})[instance_id] = row
    # Also key by engine id aliases.
    try:
        from .instances import get_instance

        eng = str(get_instance(instance_id, root).get("id") or "")
        if eng and eng != instance_id:
            data["instances"][eng] = row
    except Exception:  # noqa: BLE001
        pass
    path = _receipts_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _emit(
        "open_receipt",
        instance_id=instance_id,
        ok=bool(ok),
        detail=f"{channel_id} ok={ok} place={place or ''}",
        extra=row,
        root=root,
    )
    return row


def recent_open_ok(
    instance_id: str,
    channel_id: str,
    *,
    root: Path | None = None,
    max_age_s: float | None = None,
) -> dict[str, Any]:
    """True when a successful open for this channel landed within max_age_s."""
    root = ensure_data_layout(root)
    max_age_s = float(max_age_s if max_age_s is not None else OPEN_RECEIPT_MAX_AGE_S)
    data = load_open_receipts(root)
    row = (data.get("instances") or {}).get(instance_id) or {}
    if not row:
        try:
            from .instances import get_instance

            eng = str(get_instance(instance_id, root).get("id") or "")
            row = (data.get("instances") or {}).get(eng) or {}
        except Exception:  # noqa: BLE001
            row = {}
    age = time.time() - float(row.get("unix") or 0) if row else None
    want = str(channel_id or "").upper()
    got = str(row.get("channel_id") or "").upper()
    ok = bool(
        row
        and row.get("ok")
        and got == want
        and age is not None
        and age <= max_age_s
    )
    return {
        "ok": ok,
        "age_s": round(age, 1) if age is not None else None,
        "max_age_s": max_age_s,
        "receipt": row or None,
        "want_channel": channel_id,
    }


def texts_look_off_air(texts: list[str] | None) -> dict[str, Any]:
    blob = " ".join(str(t) for t in (texts or [])).lower()
    hit = next((frag for frag in OFF_AIR_FRAGMENTS if frag in blob), None)
    return {
        "off_air": bool(hit),
        "matched": hit,
        "method": "ui_texts",
        "blob_preview": blob[:160],
    }


def frame_looks_off_air(image_path: Path | str | None) -> dict[str, Any]:
    """Heuristic: dark slate + bright bottom caption band (CHECK EPG…)."""
    if not image_path:
        return {"ok": False, "off_air": False, "error": "no_path"}
    path = Path(image_path)
    if not path.is_file():
        return {"ok": False, "off_air": False, "error": "missing"}
    try:
        from PIL import Image, ImageStat
    except ImportError:
        return {"ok": False, "off_air": False, "error": "PIL missing"}
    try:
        im = Image.open(path).convert("RGB")
        small = im.copy()
        small.thumbnail((480, 270))
        gray = small.convert("L")
        w, h = gray.size
        # Bottom 18%: look for a thin bright text line on dark field.
        y0 = int(h * 0.82)
        band = gray.crop((int(w * 0.1), y0, int(w * 0.9), h))
        bp = list(band.getdata())
        n = len(bp) or 1
        bright = sum(1 for p in bp if p > 170) / n
        dark = sum(1 for p in bp if p < 50) / n
        bstat = ImageStat.Stat(band)
        bstd = float(bstat.stddev[0]) if bstat.stddev else 0.0
        # Full-frame: slate is mostly dark/mid with a lit logo center.
        full = list(gray.getdata())
        fn = len(full) or 1
        f_dark = sum(1 for p in full if p < 40) / fn
        f_mean = sum(full) / fn
        fstat = ImageStat.Stat(gray)
        f_std = float(fstat.stddev[0]) if fstat.stddev else 0.0
        # Off-air slate signatures:
        # 1) dark canvas + bright caption strip (CHECK EPG…)
        # 2) near-black sports placeholder (NFL shield slate) — JPEG often
        #    washes the thin caption so band_bright alone is too strict.
        # 3) yellow/gold center text on near-black (STREAM OFFLINE /
        #    NO SCHEDULED EVENT) — a11y dump is empty (canvas pixels only).
        caption = bright >= 0.035 and dark >= 0.30 and bstd >= 22
        slatey = f_dark >= 0.35 and f_mean < 95 and 18 <= f_std <= 70
        # Thin yellow copy keeps std ~12–14; prior floor of 15 missed it.
        near_black_slate = f_dark >= 0.78 and f_mean < 40 and 10 <= f_std <= 60
        yellow_frac = 0.0
        try:
            rgb = small.convert("RGB")
            cx0, cx1 = int(w * 0.15), int(w * 0.85)
            cy0, cy1 = int(h * 0.30), int(h * 0.70)
            center = rgb.crop((cx0, cy0, cx1, cy1))
            cpix = list(center.getdata())
            cn = len(cpix) or 1
            yellow = 0
            for r, g, b in cpix:
                if r >= 140 and g >= 110 and b <= 110 and (r - b) >= 40:
                    yellow += 1
            yellow_frac = yellow / cn
        except Exception:  # noqa: BLE001
            yellow_frac = 0.0
        yellow_event_slate = f_dark >= 0.80 and f_mean < 45 and yellow_frac >= 0.0015
        off = bool((caption and slatey) or near_black_slate or yellow_event_slate)
        if yellow_event_slate and not (caption and slatey):
            method = "yellow_event_slate"
        elif near_black_slate and not (caption and slatey):
            method = "near_black_slate"
        else:
            method = "frame_caption_band"
        return {
            "ok": True,
            "off_air": off,
            "method": method,
            "metrics": {
                "band_bright": round(bright, 3),
                "band_dark": round(dark, 3),
                "band_std": round(bstd, 1),
                "yellow_frac": round(yellow_frac, 4),
                "frame_dark": round(f_dark, 3),
                "frame_mean": round(f_mean, 1),
                "frame_std": round(f_std, 1),
            },
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "off_air": False, "error": str(exc)}


def classify_off_air(
    *,
    texts: list[str] | None = None,
    frame_path: str | Path | None = None,
) -> dict[str, Any]:
    text = texts_look_off_air(texts)
    frame = frame_looks_off_air(frame_path) if frame_path else {"off_air": False, "method": "skipped"}
    off = bool(text.get("off_air") or frame.get("off_air"))
    why = text.get("matched") or (
        "frame_caption_band" if frame.get("off_air") else None
    )
    return {
        "off_air": off,
        "why": why,
        "text": text,
        "frame": frame,
    }


def probe_instance_off_air(
    instance_id: str,
    *,
    root: Path | None = None,
    take_frame: bool = True,
) -> dict[str, Any]:
    """Live probe: dump texts + optional screencap → off-air verdict."""
    root = ensure_data_layout(root)
    texts: list[str] = []
    frame_path: str | None = None
    snap_kind = None
    try:
        from .streamers_recover import snapshot

        snap = snapshot(instance_id, root=root, take_frame=take_frame)
        texts = list(snap.get("texts") or [])
        frame_path = str(snap.get("frame") or "") or None
        snap_kind = snap.get("kind")
    except Exception as exc:  # noqa: BLE001
        # Fall back to desk freeze screencap only.
        try:
            from .desk_freeze import capture_freeze_frame

            shot = capture_freeze_frame(instance_id, root=root)
            if shot.get("ok"):
                frame_path = str(shot.get("path"))
        except Exception as exc2:  # noqa: BLE001
            out = {
                "ok": False,
                "off_air": False,
                "error": f"probe:{exc};{exc2}",
                "instance_id": instance_id,
            }
            _emit(
                "off_air_probe",
                instance_id=instance_id,
                ok=False,
                detail=str(out["error"]),
                extra=out,
                root=root,
            )
            return out

    # dump_dead with no texts — still score the frame.
    classified = classify_off_air(texts=texts, frame_path=frame_path)
    out = {
        "ok": True,
        "instance_id": instance_id,
        "snap_kind": snap_kind,
        "frame": frame_path,
        "texts_n": len(texts),
        **classified,
        "checked_utc": _now_iso(),
    }
    _emit(
        "off_air_probe",
        instance_id=instance_id,
        ok=not bool(out.get("off_air")),
        detail=str(out.get("why") or ("on_air" if not out.get("off_air") else "off_air")),
        extra={
            "off_air": out.get("off_air"),
            "why": out.get("why"),
            "snap_kind": snap_kind,
            "frame_metrics": (classified.get("frame") or {}).get("metrics"),
        },
        root=root,
    )
    return out


def allow_off_air_override() -> bool:
    return os.environ.get("OHUSH_ALLOW_OFF_AIR_RECORD", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def gate_start_on_air_record(
    instance_id: str,
    channel_id: str,
    *,
    root: Path | None = None,
    require_open_receipt: bool = True,
    probe: bool = True,
) -> dict[str, Any]:
    """Return ok=False when record must not start (orphan open or off-air slate)."""
    root = ensure_data_layout(root)
    cid = str(channel_id or "")
    steps: list[dict[str, Any]] = []

    if allow_off_air_override():
        return {
            "ok": True,
            "skipped": "OHUSH_ALLOW_OFF_AIR_RECORD",
            "channel_id": cid,
            "instance_id": instance_id,
            "steps": steps,
        }

    # Named linear: must have recent successful open for THIS channel.
    if require_open_receipt and cid.upper() in {c.upper() for c in NAMED_LINEAR_CHANNELS}:
        if cid.upper() not in {c.upper() for c in OPEN_RECEIPT_EXEMPT}:
            rec = recent_open_ok(instance_id, cid, root=root)
            steps.append({"step": "open_receipt_check", **rec})
            if not rec.get("ok"):
                _emit(
                    "open_receipt_missing",
                    instance_id=instance_id,
                    ok=False,
                    detail=f"need recent open ok for {cid}",
                    extra=rec,
                    root=root,
                )
                _emit(
                    "off_air_refuse",
                    instance_id=instance_id,
                    ok=False,
                    detail=f"orphan_on_air:{cid}",
                    extra={"reason": "open_receipt_missing", "channel_id": cid, **rec},
                    root=root,
                )
                return {
                    "ok": False,
                    "error": "open_receipt_missing",
                    "reason": "open_receipt_missing",
                    "channel_id": cid,
                    "instance_id": instance_id,
                    "receipt": rec,
                    "steps": steps,
                }

    off = None
    if probe:
        off = probe_instance_off_air(instance_id, root=root, take_frame=True)
        steps.append({"step": "off_air_probe", **{k: off.get(k) for k in ("off_air", "why", "snap_kind")}})
        if off.get("off_air"):
            _emit(
                "off_air_refuse",
                instance_id=instance_id,
                ok=False,
                detail=str(off.get("why") or "off_air_slate"),
                extra={"channel_id": cid, "probe": off},
                root=root,
            )
            return {
                "ok": False,
                "error": "off_air_slate",
                "reason": "off_air_slate",
                "why": off.get("why"),
                "channel_id": cid,
                "instance_id": instance_id,
                "probe": off,
                "steps": steps,
            }

    return {
        "ok": True,
        "channel_id": cid,
        "instance_id": instance_id,
        "probe": off,
        "steps": steps,
    }


def _off_air_strike_path(root: Path) -> Path:
    return ensure_data_layout(root) / "indexes" / "off_air_strikes.json"


def _bump_off_air_strike(iid: str, *, root: Path, bad: bool) -> int:
    path = _off_air_strike_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        data = {}
    row = data.get(iid) or {"n": 0}
    row["n"] = int(row.get("n") or 0) + 1 if bad else 0
    row["utc"] = _now_iso()
    data[iid] = row
    try:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    return int(row["n"])


def check_locks_off_air(
    *,
    root: Path | None = None,
    preempt: bool = True,
    strikes_to_preempt: int = 3,
) -> dict[str, Any]:
    """Walk active streamers locks; preempt takes whose newest still is off-air slate.

    One night-game still with a bright score bug must NOT kill a named take.
    Require freeze + slate across consecutive ticks (strikes) before preempt.
    """
    root = ensure_data_layout(root)
    from .instances import list_instances
    from .locks import get_lock

    issues: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    for row in list_instances(root):
        if row.get("source_kind", "streamers") != "streamers":
            continue
        if not row.get("enabled", True):
            continue
        iid = str(row.get("id") or "")
        lock = get_lock("streamers", iid, root=root)
        if not lock:
            continue
        sid = str(lock.get("session_id") or "")
        stills_dir = root / "authorized_sources" / sid / "stills"
        stills = (
            sorted(stills_dir.glob("still_*"), key=lambda p: p.stat().st_mtime)
            if stills_dir.is_dir()
            else []
        )
        if len(stills) < 3:
            continue
        # Freeze + slate heuristic on newest stills (need a streak, not one frame).
        from .frame_watch import freeze_score

        newest = stills[-1]
        prev = stills[-2]
        prev2 = stills[-3]
        fr = freeze_score(prev, newest)
        fr2 = freeze_score(prev2, prev)
        slate = frame_looks_off_air(newest)
        slate_prev = frame_looks_off_air(prev)
        frozen = bool(fr.get("frozen")) and bool(fr2.get("frozen"))
        off = bool(slate.get("off_air") and slate_prev.get("off_air") and frozen)
        # Caption band alone is soft — night games have bright score bugs.
        # Never preempt from band_bright without freeze streak.
        if not off:
            _bump_off_air_strike(iid, root=root, bad=False)
            continue
        strikes = _bump_off_air_strike(iid, root=root, bad=True)
        issue = {
            "instance_id": iid,
            "session_id": sid,
            "why": "off_air_slate",
            "freeze": fr,
            "slate": slate,
            "still": str(newest),
            "strikes": strikes,
        }
        issues.append(issue)
        _emit(
            "off_air_refuse",
            instance_id=iid,
            ok=False,
            detail=f"live_lock_off_air:{sid}:strikes={strikes}",
            extra=issue,
            root=root,
        )
        if preempt and strikes >= int(strikes_to_preempt):
            try:
                from .farm_ops import preempt_on_air

                pre = preempt_on_air(
                    iid,
                    root=root,
                    reason="off_air_slate",
                    force=True,
                )
                actions.append(pre)
            except Exception as exc:  # noqa: BLE001
                actions.append({"ok": False, "instance_id": iid, "error": str(exc)})
        else:
            actions.append(
                {
                    "ok": True,
                    "skipped": True,
                    "instance_id": iid,
                    "reason": f"off_air_strike:{strikes}/{strikes_to_preempt}",
                }
            )
    out = {
        "ok": not issues,
        "checked_utc": _now_iso(),
        "issues": issues,
        "actions": actions,
    }
    path = root / "indexes" / "OFF_AIR_GUARD.json"
    path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    return out
