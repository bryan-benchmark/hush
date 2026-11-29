"""Move one player onto the scheduled parent and child without stopping the tape.

The capture session is not stopped. Stills and audio keep writing while the
guide is on screen. Each step is appended to work/logs/schedule_walk.jsonl.
If the child row stays missing for 15 minutes, the owner is emailed. No text.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout

_PLAYER = {"player", "player_chrome", "player_fullscreen", "player_or_blank"}
_ALABAMA = ("AL |", "ALABAMA", "BIRMINGHAM", "WBMA", "WIAT", "WVTM", "WBRC")


def _log(row: dict[str, Any], root: Path) -> None:
    path = root / "work" / "logs" / "schedule_walk.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


_MISS_WAIT_S = 15 * 60


def _miss_state_path(root: Path) -> Path:
    return root / "work" / "logs" / "schedule_miss_state.json"


def _load_miss_state(root: Path) -> dict[str, Any]:
    path = _miss_state_path(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_miss_state(root: Path, state: dict[str, Any]) -> None:
    path = _miss_state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _hold_path(root: Path) -> Path:
    return root / "work" / "logs" / "fullscreen_hold.json"


def _load_holds(root: Path) -> dict[str, Any]:
    try:
        raw = json.loads(_hold_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_holds(root: Path, state: dict[str, Any]) -> None:
    path = _hold_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def clear_playback_hold(instance_id: str, *, root: Path) -> bool:
    """Drop one player's settled-picture mark after that player itself is gone."""
    state = _load_holds(root)
    if instance_id not in state:
        return False
    state.pop(instance_id, None)
    _save_holds(root, state)
    return True


def note_playback_hold(
    instance_id: str,
    channel_id: str,
    *,
    kind: str,
    chosen: str = "",
    parent: str = "",
    root: Path,
) -> None:
    """Remember a settled picture so the next check does not open the guide."""
    state = _load_holds(root)
    state[instance_id] = {
        "channel_id": str(channel_id or "").upper(),
        "kind": kind,
        "chosen": chosen,
        "parent": parent,
        "utc": datetime.now(timezone.utc).isoformat(),
    }
    _save_holds(root, state)


def playback_hold(instance_id: str, channel_id: str, *, root: Path) -> dict[str, Any] | None:
    """Skip the guide when this schedule channel is already settled.

    A new channel id is a different show, so the hold does not apply.
    A missed double-tap keeps the 15-minute email clock running.
    """
    row = _load_holds(root).get(instance_id)
    if not isinstance(row, dict):
        return None
    want = str(channel_id or "").upper()
    if not want or str(row.get("channel_id") or "").upper() != want:
        return None
    kind = str(row.get("kind") or "")
    if kind == "fullscreen":
        held = {
            "ok": True,
            "skipped": True,
            "reason": "fullscreen_hold",
            "chosen": row.get("chosen"),
            "parent": row.get("parent"),
        }
    elif kind == "tap_miss":
        _email_missing(
            instance_id,
            parent=str(row.get("parent") or ""),
            child=str(row.get("chosen") or ""),
            detail="double_tap_target_missing",
            root=root,
        )
        held = {
            "ok": False,
            "skipped": True,
            "reason": "tap_miss_hold",
            "chosen": row.get("chosen"),
            "parent": row.get("parent"),
            "error": "not_fullscreen",
        }
    else:
        return None
    _log(
        {
            "utc": datetime.now(timezone.utc).isoformat(),
            "instance_id": instance_id,
            "parent": row.get("parent"),
            "child": row.get("chosen"),
            "step": "playback_hold",
            "recording": "left_running",
            "ok": held["ok"],
            "reason": held["reason"],
            "channel_id": want,
        },
        root,
    )
    return held


def _clear_channel_miss(instance_id: str, *, parent: str, child: str, root: Path) -> None:
    state = _load_miss_state(root)
    key = f"{instance_id}:{parent}:{child}"
    if key in state:
        state.pop(key, None)
        _save_miss_state(root, state)


def _email_missing(instance_id: str, *, parent: str, child: str, detail: str, root: Path) -> None:
    """Email once the same channel has been missing for 15 minutes. No text."""
    state = _load_miss_state(root)
    key = f"{instance_id}:{parent}:{child}"
    now = datetime.now(timezone.utc)
    row = state.get(key) if isinstance(state.get(key), dict) else {}
    since_raw = str(row.get("since") or "")
    try:
        since = datetime.fromisoformat(since_raw)
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
    except ValueError:
        since = now
        row = {"since": now.isoformat(), "alerted": False}
    if not row.get("since"):
        row = {"since": now.isoformat(), "alerted": False}
        since = now
    elapsed = (now - since).total_seconds()
    row["last_detail"] = detail
    row["last_utc"] = now.isoformat()
    if elapsed >= _MISS_WAIT_S and not row.get("alerted"):
        try:
            from .notify import notify

            notify(
                "schedule_channel_missing",
                detail=_miss_email_text(
                    instance_id,
                    parent=parent,
                    child=child,
                    detail=detail,
                    minutes=int(elapsed // 60),
                ),
                dedupe_key=f"{instance_id}:{parent}:{child}",
                force=False,
                channels="email",
                root=root,
            )
            row["alerted"] = True
        except Exception:
            pass
    state[key] = row
    _save_miss_state(root, state)


def _miss_email_text(
    instance_id: str,
    *,
    parent: str,
    child: str,
    detail: str,
    minutes: int,
) -> str:
    """A missing row is not the same failure as a selected row that stayed in the guide."""
    if detail in {"double_tap_target_missing", "not_fullscreen"}:
        return (
            f"{instance_id} selected {child!r} under {parent} "
            f"and the picture did not go fullscreen for {minutes} minutes."
        )
    return (
        f"{instance_id} could not find {child!r} under {parent} "
        f"for {minutes} minutes. {detail}"
    )


def _row_xy(found: dict[str, Any]) -> tuple[int, int] | None:
    """Center of the row that was just tapped. Used when the next dump is empty."""
    tap = found.get("tap") if isinstance(found.get("tap"), dict) else None
    raw = tap.get("xy") if isinstance(tap, dict) else None
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        return int(raw[0]), int(raw[1])
    except (TypeError, ValueError):
        return None


def walk_channel(
    instance_id: str,
    *,
    parent: str,
    child: str,
    alabama: bool = False,
    also_parents: list[str] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Parent section, then the child row, then a double-tap to fullscreen.

    Does not stop or restart the recording.
    """
    from .guide_catalog import _backs_for_parent_read, _rail_labels
    from .streamers_nav import (
        _ensure_instance,
        _local_nets_for_section,
        _row_is_local_child,
        assert_parent_group,
        atom_back,
        atom_double_open_channel,
        atom_open_row,
        atom_open_section,
        observe,
    )

    root = ensure_data_layout(root)
    # The daily parent read writes the names. Tap those, not a stale spelling.
    parent = assert_parent_group(parent, root)
    resolved_also: list[str] = []
    for extra in also_parents or []:
        name = assert_parent_group(str(extra or ""), root)
        if name and name not in resolved_also and name != parent:
            resolved_also.append(name)
    also_parents = resolved_also
    traj = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + instance_id
    steps: list[dict[str, Any]] = []

    def mark(step: str, payload: dict[str, Any]) -> None:
        row = {
            "utc": datetime.now(timezone.utc).isoformat(),
            "instance_id": instance_id,
            "parent": parent,
            "child": child,
            "step": step,
            "recording": "left_running",
            **payload,
        }
        steps.append(row)
        _log(row, root)

    mark("start", {"alabama": alabama})
    try:
        inst = _ensure_instance(instance_id, root)
    except Exception as exc:
        mark("instance", {"ok": False, "error": str(exc)})
        _email_missing(instance_id, parent=parent, child=child, detail=str(exc), root=root)
        return {"ok": False, "error": str(exc), "steps": steps}

    obs = observe(inst, root=root, traj_id=traj, step=0, tag="identify")
    mark(
        "identify",
        {
            "place": obs.get("place"),
            "fullscreen": obs.get("place") in _PLAYER,
            "texts_head": (obs.get("texts_head") or [])[:12],
        },
    )

    # Same path as the daily parent read. A fullscreen picture takes two
    # Backs. A station list takes one. Stop when the left column has real
    # section names. The corner header is not that column.
    texts = list(obs.get("texts") or [])
    labels = _rail_labels(obs.get("ui"))
    want_nets = _local_nets_for_section(parent)
    in_wanted = bool(want_nets) and any(
        _row_is_local_child(str(t), want_nets) for t in texts
    )
    in_amazon = "AMAZON" in parent.upper() and any(
        str(t).strip().upper().startswith("AMZN") for t in texts
    )
    planned = 0 if (in_wanted or in_amazon or len(labels) >= 3) else _backs_for_parent_read(
        place=str(obs.get("place") or ""),
        dump_ok=bool(obs.get("dump_ok")),
        labels=labels,
    )
    backs = 0
    via = "already"
    while backs < planned and len(labels) < 3 and not in_wanted:
        atom_back(inst)
        backs += 1
        via = f"back_{backs}"
        obs = observe(inst, root=root, traj_id=traj, step=backs, tag=f"after_back_{backs}")
        texts = list(obs.get("texts") or [])
        labels = _rail_labels(obs.get("ui"))
        in_wanted = bool(want_nets) and any(
            _row_is_local_child(str(t), want_nets) for t in texts
        )
    mark(
        "leave_player",
        {
            "ok": True,
            "via": via,
            "backs": backs,
            "planned": planned,
            "left": labels[:8],
            "error": None,
        },
    )

    sections = [parent]
    for extra in also_parents or []:
        if extra and extra not in sections:
            sections.append(extra)
    match = "AL |" if alabama else child
    prefer = ["Alabama", "Birmingham", "WBMA", "WIAT", "WVTM", "WBRC"] if alabama else [child]
    found: dict[str, Any] = {"ok": False}
    chosen = ""
    opened: dict[str, Any] = {"ok": False}
    for nth, section in enumerate(sections):
        obs = observe(inst, root=root, traj_id=traj, step=2 + nth * 10, tag="before_parent")
        opened = atom_open_section(
            inst, obs, section=section, root=root, traj_id=traj, step=3 + nth * 10
        )
        mark("parent", {
            "ok": opened.get("ok"),
            "error": opened.get("error"),
            "matched": opened.get("matched_label"),
            "tap": opened.get("tap"),
            "mode": opened.get("mode"),
            "section": section,
        })
        if not opened.get("ok"):
            continue
        parent = section
        obs = observe(inst, root=root, traj_id=traj, step=4 + nth * 10, tag="before_child")
        found = atom_open_row(
            inst,
            obs,
            match=match,
            prefer=prefer,
            reject=[],
            root=root,
            traj_id=traj,
            step=5 + nth * 10,
            require_sports_parent=False,
        )
        if alabama and not found.get("ok"):
            obs = observe(inst, root=root, traj_id=traj, step=6 + nth * 10, tag="alabama_retry")
            found = atom_open_row(
                inst,
                obs,
                match="Alabama",
                prefer=prefer,
                reject=[],
                root=root,
                traj_id=traj,
                step=7 + nth * 10,
                require_sports_parent=False,
            )
        chosen = str(found.get("chosen") or "")
        mark("child", {
            "ok": found.get("ok"),
            "chosen": chosen,
            "error": found.get("error"),
            "section": section,
        })
        if found.get("ok") and not (alabama and not any(tok in chosen.upper() for tok in _ALABAMA)):
            break
    if not found.get("ok") or (alabama and not any(tok in chosen.upper() for tok in _ALABAMA)):
        if not opened.get("ok"):
            detail = str(opened.get("error") or "section_not_found")
        else:
            detail = str(found.get("error") or found.get("lesson") or "child row not on screen")
        mark("missing", {"detail": detail})
        _email_missing(instance_id, parent=parent, child=child, detail=detail, root=root)
        return {"ok": False, "error": "channel_not_found", "steps": steps, "chosen": chosen}

    _clear_channel_miss(instance_id, parent=parent, child=child, root=root)
    saved_xy = _row_xy(found)
    obs = observe(inst, root=root, traj_id=traj, step=8, tag="after_select")
    if obs.get("place") in _PLAYER:
        mark("fullscreen", {"ok": True, "place": obs.get("place"), "via": "already_player"})
        return {"ok": True, "chosen": chosen, "steps": steps, "place": obs.get("place")}

    punch = atom_double_open_channel(inst, obs, match=chosen, fallback_xy=saved_xy)
    obs2 = observe(inst, root=root, traj_id=traj, step=9, tag="after_double")
    full = _picture_up(obs2, punch)
    mark(
        "fullscreen",
        {
            "ok": full,
            "place": obs2.get("place"),
            "punch": punch.get("ok"),
            "error": punch.get("error"),
            "via": punch.get("via"),
            "saved_xy": list(saved_xy) if saved_xy else None,
        },
    )
    if not full:
        # The row is already selected. One more tap on that same row.
        obs = observe(inst, root=root, traj_id=traj, step=10, tag="before_retry_tap")
        punch = atom_double_open_channel(inst, obs, match=chosen, fallback_xy=saved_xy)
        obs2 = observe(inst, root=root, traj_id=traj, step=11, tag="after_retry_tap")
        full = _picture_up(obs2, punch)
        mark(
            "fullscreen_retry",
            {
                "ok": full,
                "place": obs2.get("place"),
                "punch": punch.get("ok"),
                "error": punch.get("error"),
                "via": punch.get("via"),
            },
        )
    if not full:
        return {"ok": False, "error": "not_fullscreen", "steps": steps, "chosen": chosen}
    return {"ok": True, "chosen": chosen, "steps": steps, "place": obs2.get("place")}


def _picture_up(obs: dict[str, Any], punch: dict[str, Any]) -> bool:
    """Fullscreen video has no buttons. An empty dump after a real tap is the picture."""
    place = str(obs.get("place") or "")
    if place in _PLAYER:
        return True
    return bool(punch.get("ok")) and place in {"dump_dead", "unknown"}


def open_assigned(
    instance_id: str,
    channel_id: str,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Open the scheduled channel from the guide. No saved shortcut."""
    from .touch_channel import load_assignment_for_instance

    from .demand_sessions import sport_guide_parents

    root = ensure_data_layout(root)
    asg = load_assignment_for_instance(instance_id, root=root) or {}
    cid = str(channel_id or asg.get("channel_id") or "").strip()
    held = playback_hold(instance_id, cid, root=root)
    if held:
        return held
    cid_u = cid.upper()
    parent = str(asg.get("schedule_parent") or "")
    child = str(asg.get("schedule_child") or asg.get("title") or "")
    local = asg.get("local") if isinstance(asg.get("local"), dict) else {}
    is_local = (
        "LOCAL" in cid_u
        or cid_u.endswith("_FLAGSHIP")
        or bool(local)
        or bool(asg.get("any_us_local"))
    )
    alabama = False
    also: list[str] = []
    named = [
        str(p).strip()
        for p in (asg.get("schedule_parents") or [])
        if str(p).strip()
    ]
    guide_row = str(asg.get("schedule_guide_row") or asg.get("guide_row") or "").strip()
    sport = () if is_local else sport_guide_parents(
        str(asg.get("title") or child), asg.get("sources")
    )
    if cid_u == "PRIME_VIDEO" and not is_local:
        # Prime games air on the Amazon Sports rail. Sport packs are only
        # the fallback when the schedule call did not name a parent.
        ordered: list[str] = []
        for name in ["AMAZON SPORTS", *named, *(sport if not named else ())]:
            if name and name not in ordered:
                ordered.append(name)
        named = ordered[:5]
    else:
        named = named[:5]
    if named and not is_local:
        parent = named[0]
        also = named[1:]
        child = guide_row or child or cid
    elif sport:
        parent = sport[0]
        also = list(sport[1:])
        child = child or cid
    elif is_local:
        net = str(local.get("network") or "")
        if not net:
            for name in ("ABC", "CBS", "NBC", "FOX"):
                if name in cid_u:
                    net = name
                    break
        parent = f"US {net} SECTION" if net else (parent or cid)
        child = child or "AL |"
        alabama = True
    else:
        # Channel ids and saved routes (ESPN_US, Amazon Sports) are not parents.
        return {
            "ok": False,
            "error": "no_sport_parent",
            "skipped": False,
            "parent": "",
            "child": child,
        }
    try:
        opened = walk_channel(
            instance_id,
            parent=parent,
            child=child,
            alabama=alabama,
            also_parents=also,
            root=root,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": str(exc),
            "skipped": False,
            "parent": parent,
            "child": child,
        }
    chosen = str(opened.get("chosen") or "")
    if opened.get("ok"):
        note_playback_hold(
            instance_id,
            cid,
            kind="fullscreen",
            chosen=chosen,
            parent=parent,
            root=root,
        )
    elif opened.get("error") == "not_fullscreen" and chosen:
        note_playback_hold(
            instance_id,
            cid,
            kind="tap_miss",
            chosen=chosen,
            parent=parent,
            root=root,
        )
        _email_missing(
            instance_id,
            parent=parent,
            child=chosen,
            detail="double_tap_target_missing",
            root=root,
        )
    return {
        "ok": bool(opened.get("ok")),
        "error": opened.get("error"),
        "skipped": False,
        "selected_title": chosen,
        "place": opened.get("place"),
        "parent": parent,
        "child": child,
    }


def apply_current(*, root: Path | None = None) -> dict[str, Any]:
    """Walk the enabled players onto the current half-hour, in rank order."""
    from .demand_sessions import sport_guide_parents
    from .desk_orchestrator import enabled_streamers
    from .schedule_research import load_research

    root = ensure_data_layout(root)
    research = load_research(root) or {}
    now = datetime.now().astimezone()
    slot = None
    for sl in research.get("slots") or []:
        try:
            st = datetime.fromisoformat(str(sl.get("start_et")))
            en = datetime.fromisoformat(str(sl.get("end_et")))
        except ValueError:
            continue
        if st.tzinfo is None or en.tzinfo is None:
            continue
        if st.astimezone() <= now < en.astimezone():
            slot = sl
            break
    players = enabled_streamers(root)
    tops = list((slot or {}).get("top") or [])
    out: list[dict[str, Any]] = []
    for i, inst in enumerate(players):
        if i >= len(tops):
            break
        row = tops[i]
        iid = str(inst.get("id") or "")
        title = str(row.get("title") or "")
        cid = str(row.get("channel_id") or "")
        net = cid.upper()
        named = [
            str(p).strip()
            for p in (row.get("parents") or row.get("schedule_parents") or [])
            if str(p).strip()
        ][:5]
        guide_row = str(row.get("guide_row") or row.get("schedule_guide_row") or title)
        if named and net not in {"ABC", "CBS", "NBC", "FOX"}:
            result = walk_channel(
                iid,
                parent=named[0],
                child=guide_row or title,
                also_parents=named[1:],
                root=root,
            )
        elif net in {"ABC", "CBS", "NBC", "FOX"}:
            result = walk_channel(
                iid,
                parent=f"US {net} SECTION",
                child=title,
                alabama=True,
                root=root,
            )
        elif sport_guide_parents(title, row.get("sources")):
            sections = sport_guide_parents(title, row.get("sources"))
            result = walk_channel(
                iid,
                parent=sections[0],
                child=title,
                also_parents=list(sections[1:]),
                root=root,
            )
        else:
            result = {"ok": False, "error": f"no_walk_for:{cid}", "skipped": True}
        out.append({"instance_id": iid, "channel_id": cid, "title": title, **result})
    return {"ok": all(r.get("ok") for r in out) if out else False, "players": out}
