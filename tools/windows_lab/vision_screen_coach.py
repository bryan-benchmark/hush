"""Screen coach — vision decides *where* we are; atoms still tap.

Triggers only (never every desk tick / picture heartbeat):
  - ``heartbeat_fail`` — picture/audio heartbeat failed and we are about to recover
  - ``nav_route_start`` / ``nav_atom_fail`` — opening a channel for a task / recording
  - ``start_record_nav`` — start-record path needs a channel change

Vision proposes ``{place, parent, child_or_query, next_atom, confidence}``.
Existing ``run_atom`` / recover atoms execute. Dump stays the fast path.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

DEFAULT_VISION_MODEL = os.environ.get("OHUSH_VISION_MODEL", "moondream:latest")
OLLAMA_URL = os.environ.get("OHUSH_OLLAMA_URL", "http://127.0.0.1:11434")
COACH_ENABLED = os.environ.get("OHUSH_VISION_COACH", "1").strip().lower() not in {
    "0",
    "false",
    "no",
}
MIN_CONFIDENCE = float(os.environ.get("OHUSH_VISION_COACH_MIN_CONF", "0.45"))

# Allowed triggers — anything else is refused (no free vision on desk ticks).
ALLOWED_TRIGGERS = frozenset(
    {
        "heartbeat_fail",
        "nav_route_start",
        "nav_atom_fail",
        "start_record_nav",
    }
)

PLACES = frozenset(
    {
        "epg_grid",
        "section_rail",
        "section_grid",
        "player",
        "search",
        "bs_home",
        "login",
        "other",
    }
)

# Atoms the coach may propose — must match streamers_nav.run_atom / recover safe ops.
NEXT_ATOMS = frozenset(
    {
        "back",
        "ensure_guide",
        "tap_all_channels",
        "open_section",
        "open_row",
        "keyevent_open",
        "rematchimize",
        "none",
    }
)

FALLBACK_PARENTS = (
    "US SPORTS",
    "US ENTERTAINMENT",
    "US NEWS",
    "US MOVIES",
    "US DOCUMENTARY",
    "US KIDS",
    "NFL TEAMS/CHANNELS",
)

KNOWN_CHILDREN = (
    "US: TNT",
    "US: ESPN",
    "US: ESPN 2",
    "US: ESPN2",
    "US: FOX SPORTS 1",
    "US: FOX SPORTS 2",
    "US: NBC",
    "US: CBS",
    "US: ABC",
    "US: FOX",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_path(root: Path | None = None) -> Path:
    return ensure_data_layout(root) / "indexes" / "vision_screen_coach.jsonl"


def _append(row: dict[str, Any], root: Path | None = None) -> None:
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _allowed_parents(root: Path | None = None) -> set[str]:
    out = set(FALLBACK_PARENTS)
    try:
        from .streamers_nav import load_tv_groups

        out.update(load_tv_groups(root))
    except Exception:
        pass
    return {p.strip() for p in out if p and str(p).strip()}


def _allowed_children(root: Path | None = None) -> set[str]:
    out = set(KNOWN_CHILDREN)
    try:
        from .streamers_nav import load_routes

        routes = (load_routes(root).get("routes") or {})
        for r in routes.values():
            if not isinstance(r, dict):
                continue
            child = str(r.get("child") or "").strip()
            if child:
                out.add(child)
    except Exception:
        pass
    return out


def _parse_coach_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    m = re.search(r"\{[^{}]*\}", text, re.S)
    if m:
        try:
            row = json.loads(m.group(0))
            if isinstance(row, dict):
                return row
        except json.JSONDecodeError:
            pass
    place_m = re.search(
        r'"place"\s*:\s*"(epg_grid|section_rail|section_grid|player|search|bs_home|login|other)"',
        text,
        re.I,
    )
    atom_m = re.search(
        r'"next_atom"\s*:\s*"(back|ensure_guide|tap_all_channels|open_section|open_row|keyevent_open|rematchimize|none)"',
        text,
        re.I,
    )
    conf_m = re.search(r'"confidence"\s*:\s*([0-9]*\.?[0-9]+)', text)
    parent_m = re.search(r'"parent"\s*:\s*"([^"]{0,80})"', text)
    child_m = re.search(r'"child_or_query"\s*:\s*"([^"]{0,80})"', text)
    detail_m = re.search(r'"detail"\s*:\s*"([^"]{0,160})"', text)
    return {
        "place": (place_m.group(1).lower() if place_m else "other"),
        "parent": (parent_m.group(1) if parent_m else None) or None,
        "child_or_query": (child_m.group(1) if child_m else None) or None,
        "next_atom": (atom_m.group(1).lower() if atom_m else "none"),
        "confidence": float(conf_m.group(1)) if conf_m else 0.0,
        "detail": detail_m.group(1) if detail_m else text[:160],
    }


def _normalize_parent(raw: Any, *, allowed: set[str]) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() in {"null", "none", "n/a", "-"}:
        return None
    s = re.sub(r"\s+SECTION$", "", s, flags=re.I).strip()
    if s in allowed:
        return s
    low = s.lower()
    for p in allowed:
        if p.lower() == low:
            return p
    return None  # refuse hallucination


def _normalize_child(raw: Any, *, allowed: set[str], goal_child: str | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() in {"null", "none", "n/a", "-"}:
        return None
    if goal_child and s.lower() == goal_child.lower():
        return goal_child
    for c in allowed:
        if c.lower() == s.lower():
            return c
    # Permit goal aliases like "TNT" → "US: TNT" when goal is set.
    if goal_child and goal_child.upper().endswith(s.upper()) and len(s) >= 3:
        return goal_child
    if s.upper().startswith("US:") and any(s.upper() == c.upper() for c in allowed):
        return next(c for c in allowed if c.upper() == s.upper())
    return None


def validate_hint(
    raw: dict[str, Any],
    *,
    root: Path | None = None,
    goal_parent: str | None = None,
    goal_child: str | None = None,
) -> dict[str, Any]:
    """Allowlist place/parent/child/next_atom. Reject hallucinations."""
    parents = _allowed_parents(root)
    children = _allowed_children(root)
    place = str(raw.get("place") or "other").lower().strip()
    if place not in PLACES:
        place = "other"
    next_atom = str(raw.get("next_atom") or "none").lower().strip()
    if next_atom not in NEXT_ATOMS:
        next_atom = "none"
    try:
        conf = float(raw.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    conf = max(0.0, min(1.0, conf))

    parent = _normalize_parent(raw.get("parent"), allowed=parents)
    if parent is None and goal_parent:
        # Prefer stated goal parent when vision omitted / garbled it.
        parent = _normalize_parent(goal_parent, allowed=parents)

    child = _normalize_child(
        raw.get("child_or_query"),
        allowed=children,
        goal_child=goal_child,
    )
    if child is None and goal_child and next_atom == "open_row":
        child = _normalize_child(goal_child, allowed=children | {goal_child}, goal_child=goal_child)

    # open_section without a known parent → refuse.
    if next_atom == "open_section" and not parent:
        next_atom = "none"
    # open_row without a known child → refuse.
    if next_atom == "open_row" and not child:
        next_atom = "none"

    accepted = next_atom != "none" and conf >= MIN_CONFIDENCE
    return {
        "place": place,
        "parent": parent,
        "child_or_query": child,
        "next_atom": next_atom,
        "confidence": round(conf, 3),
        "detail": str(raw.get("detail") or "")[:200],
        "accepted": accepted,
        "reject_reason": None
        if accepted
        else (
            "low_confidence"
            if conf < MIN_CONFIDENCE
            else ("none_atom" if next_atom == "none" else "filtered")
        ),
    }


def coach_frame(
    image_path: Path,
    *,
    trigger: str,
    goal_parent: str | None = None,
    goal_child: str | None = None,
    texts_head: list[str] | None = None,
    model: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """One vision call → validated nav hint. Refuses unknown triggers."""
    root = ensure_data_layout(root)
    trigger = str(trigger or "").strip()
    if trigger not in ALLOWED_TRIGGERS:
        row = {
            "ok": False,
            "error": f"trigger_not_allowed:{trigger}",
            "trigger": trigger,
            "lesson": "Coach only runs on heartbeat_fail or channel-nav / start-record.",
            "checked_utc": _now(),
        }
        _append(row, root)
        return row
    if not COACH_ENABLED:
        return {"ok": False, "error": "OHUSH_VISION_COACH=0", "trigger": trigger}
    try:
        from .farm_resources import vision_ram_ok

        gate = vision_ram_ok()
        if not gate.get("ok"):
            row = {
                "ok": False,
                "error": str(gate.get("error") or "ram_pressure"),
                "trigger": trigger,
                "skipped": "ram_pressure",
                "avail_gb": gate.get("avail_gb"),
                "checked_utc": _now(),
            }
            _append(row, root)
            return row
    except Exception:
        pass
    path = Path(image_path)
    if not path.is_file():
        return {"ok": False, "error": f"missing_frame:{path}", "trigger": trigger}

    model = model or DEFAULT_VISION_MODEL
    texts_snip = " | ".join(str(t) for t in (texts_head or [])[:24])[:400]
    goal_bits = []
    if goal_parent:
        goal_bits.append(f"want_parent={goal_parent}")
    if goal_child:
        goal_bits.append(f"want_child={goal_child}")
    goal_line = (" Goal: " + " ".join(goal_bits) + ".") if goal_bits else ""

    prompt = (
        "Look at this Android TV / Streamers emulator screenshot. "
        "Reply with ONE line JSON only, keys: "
        "place (epg_grid|section_rail|section_grid|player|search|bs_home|login|other), "
        "parent (US SPORTS|US ENTERTAINMENT|US NEWS|null), "
        "child_or_query (channel like US: TNT or null), "
        "next_atom (back|ensure_guide|tap_all_channels|open_section|open_row|"
        "keyevent_open|rematchimize|none), "
        "confidence (0.0-1.0), detail (short). "
        "epg_grid=program schedule grid; section_rail=All channels / group list; "
        "section_grid=inside a SECTION with channel rows; player=fullscreen video; "
        "bs_home=BlueStacks home. "
        "If stuck in wrong EPG/parent, next_atom=back. "
        "If need the goal parent, next_atom=open_section with that parent. "
        "If goal child visible, next_atom=open_row."
        f"{goal_line}"
        + (f" Accessibility texts: {texts_snip}" if texts_snip else "")
    )

    try:
        raw_bytes = path.read_bytes()
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        body = {
            "model": model,
            "prompt": prompt,
            "images": [b64],
            "stream": False,
            "keep_alive": 0,
        }
        req = urllib.request.Request(
            f"{OLLAMA_URL.rstrip('/')}/api/generate",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        text = str(payload.get("response") or "").strip()
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        row = {
            "ok": False,
            "error": str(e),
            "trigger": trigger,
            "backend": "ollama",
            "model": model,
            "checked_utc": _now(),
        }
        _append(row, root)
        return row
    finally:
        try:
            from .farm_draft import unload_ollama_model

            unload_ollama_model(model)
        except Exception:
            pass

    parsed = _parse_coach_json(text)
    hint = validate_hint(
        parsed,
        root=root,
        goal_parent=goal_parent,
        goal_child=goal_child,
    )
    row = {
        "ok": True,
        "backend": "ollama",
        "model": model,
        "trigger": trigger,
        "path": str(path),
        "raw": text[:500],
        "parsed": parsed,
        "hint": hint,
        "goal_parent": goal_parent,
        "goal_child": goal_child,
        "checked_utc": _now(),
    }
    _append(row, root)
    return row


def atom_params_from_hint(
    hint: dict[str, Any],
    *,
    goal_parent: str | None = None,
    goal_child: str | None = None,
    route: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map a validated hint to run_atom params."""
    route = route or {}
    op = str(hint.get("next_atom") or "none")
    parent = hint.get("parent") or goal_parent or route.get("parent")
    child = hint.get("child_or_query") or goal_child or route.get("child")
    if op == "ensure_guide":
        # Entertainment / TNT: do not force US SPORTS.
        need = True
        if parent and str(parent).upper() != "US SPORTS":
            need = False
        if goal_parent and str(goal_parent).upper() != "US SPORTS":
            need = False
        return {"op": op, "need_us_sports": need}
    if op == "open_section":
        return {"op": op, "section": parent, "optional": False}
    if op == "open_row":
        prefer = list(route.get("prefer") or [])
        if child and child not in prefer:
            prefer = [child, *prefer]
        return {
            "op": op,
            "match": child,
            "prefer": prefer or ([child] if child else []),
            "reject": list(route.get("reject") or []),
            "avoid_substr": list(route.get("avoid_substr") or []),
            "require_sports_parent": bool(
                str(parent or goal_parent or route.get("parent") or "US SPORTS").upper()
                == "US SPORTS"
            ),
        }
    return {"op": op}


def apply_coach_atom(
    instance: dict[str, Any],
    obs: dict[str, Any],
    hint: dict[str, Any],
    *,
    root: Path,
    traj_id: str,
    step: int,
    goal_parent: str | None = None,
    goal_child: str | None = None,
    route: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one allowlisted atom from a coach hint. No free-form clicks."""
    if not hint.get("accepted"):
        return {
            "ok": False,
            "skipped": True,
            "reason": hint.get("reject_reason") or "hint_not_accepted",
            "hint": hint,
        }
    params = atom_params_from_hint(
        hint,
        goal_parent=goal_parent,
        goal_child=goal_child,
        route=route,
    )
    op = str(params.pop("op"))
    if op == "none":
        return {"ok": False, "skipped": True, "reason": "none_atom", "hint": hint}

    from .streamers_nav import run_atom

    result = run_atom(
        op,
        instance,
        obs,
        params,
        root=root,
        traj_id=traj_id,
        step=step,
        state=state if state is not None else {},
    )
    return {
        "ok": bool(result.get("ok")),
        "op": op,
        "params": params,
        "hint": hint,
        "result": {k: v for k, v in result.items() if k != "tap"},
        "lesson": (
            f"Vision coach ({hint.get('place')}) → {op} "
            f"(conf={hint.get('confidence')}). "
            + str(result.get("lesson") or "")
        ).strip(),
    }


def coach_from_obs(
    obs: dict[str, Any],
    *,
    trigger: str,
    goal_parent: str | None = None,
    goal_child: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Convenience: pull frame + texts from an observe() dict."""
    frame = obs.get("frame")
    if not frame:
        return {"ok": False, "error": "no_frame", "trigger": trigger}
    return coach_frame(
        Path(frame),
        trigger=trigger,
        goal_parent=goal_parent,
        goal_child=goal_child,
        texts_head=list(obs.get("texts_head") or obs.get("texts") or [])[:30],
        root=root,
    )


def coach_once_for_instance(
    instance_id: str,
    *,
    trigger: str,
    goal_parent: str | None = None,
    goal_child: str | None = None,
    root: Path | None = None,
    apply: bool = True,
) -> dict[str, Any]:
    """Snapshot + coach (+ optional one atom). Used from heartbeat_fail."""
    root = ensure_data_layout(root)
    if trigger not in ALLOWED_TRIGGERS:
        return {"ok": False, "error": f"trigger_not_allowed:{trigger}"}

    from .instances import connect_adb, get_instance, launch_bluestacks, wait_for_adb
    from .streamers_nav import observe
    import uuid

    inst = get_instance(instance_id, root)
    launch_bluestacks(inst, launch_app=True)
    connect_adb(inst)
    if not wait_for_adb(inst, seconds=30):
        return {"ok": False, "error": "adb_not_ready", "trigger": trigger}

    traj_id = "coach_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:6]
    obs = observe(inst, root=root, traj_id=traj_id, step=0, tag=f"coach_{trigger}")
    vision = coach_from_obs(
        obs,
        trigger=trigger,
        goal_parent=goal_parent,
        goal_child=goal_child,
        root=root,
    )
    out: dict[str, Any] = {
        "ok": bool(vision.get("ok")),
        "trigger": trigger,
        "instance_id": instance_id,
        "place_dump": obs.get("place"),
        "vision": vision,
        "hint": (vision.get("hint") if isinstance(vision.get("hint"), dict) else None),
        "traj_id": traj_id,
        "checked_utc": _now(),
    }
    if not apply or not out.get("hint") or not out["hint"].get("accepted"):
        return out

    applied = apply_coach_atom(
        inst,
        obs,
        out["hint"],
        root=root,
        traj_id=traj_id,
        step=1,
        goal_parent=goal_parent,
        goal_child=goal_child,
    )
    out["applied"] = applied
    out["ok"] = bool(applied.get("ok")) or bool(vision.get("ok"))
    return out
