"""Seat agent — one owner per Streamers seat.

Logical contract:
  board.now_chunk[seat] = WANT
  make reality match WANT; never stop tape until open proves;
  proof is bound to the live session_id; hung work is killable per seat.

Desk and watchdog both call ``reconcile_seat`` — no split-brain.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout, farm_dir

FILLER = frozenset({"", "ON_AIR", "ON_AIR_CONTINUE"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _phase_path(root: Path, instance_id: str) -> Path:
    d = farm_dir(root) / "seat_phases"
    d.mkdir(parents=True, exist_ok=True)
    safe = str(instance_id or "unknown").replace("/", "_").replace("\\", "_")
    return d / f"{safe}.json"


def write_phase(
    instance_id: str,
    *,
    phase: str,
    want: str | None = None,
    prior_session: str | None = None,
    root: Path | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    root = ensure_data_layout(root)
    row = {
        "instance_id": instance_id,
        "phase": phase,
        "want": want,
        "prior_session": prior_session,
        "pid": os.getpid(),
        "updated_unix": time.time(),
        "updated_utc": _now_iso(),
        **(extra or {}),
    }
    _phase_path(root, instance_id).write_text(
        json.dumps(row, indent=2), encoding="utf-8"
    )


def clear_phase(instance_id: str, *, root: Path | None = None) -> None:
    root = ensure_data_layout(root)
    try:
        _phase_path(root, instance_id).unlink(missing_ok=True)
    except TypeError:
        p = _phase_path(root, instance_id)
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def read_phase(instance_id: str, *, root: Path | None = None) -> dict[str, Any] | None:
    root = ensure_data_layout(root)
    p = _phase_path(root, instance_id)
    if not p.is_file():
        return None
    try:
        row = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    return row if isinstance(row, dict) else None


def board_want(
    instance_id: str, *, root: Path | None = None
) -> dict[str, Any]:
    """Current board channel for this seat (Checkpoint A now_chunk / booking)."""
    from .touch_channel import load_assignment_for_instance

    root = ensure_data_layout(root)
    asg = load_assignment_for_instance(instance_id, root=root) or {}
    cid = str(asg.get("channel_id") or "").strip()
    out = {
        "channel_id": cid,
        "want": cid.upper(),
        "named": cid.upper() not in FILLER,
        "assignment": asg,
    }
    # #region agent log
    try:
        from pathlib import Path as _P
        import time as _time

        _board = root / "indexes" / "recording_schedule.json"
        _src = None
        _doc = None
        if _board.is_file():
            _raw = json.loads(_board.read_text(encoding="utf-8"))
            _src = _raw.get("source")
            _doc = _raw.get("want_doctrine")
        _dbg = _P(r"c:\Users\faceo\Projects\ohush\.cursor\debug-d3edd5.log")
        with _dbg.open("a", encoding="utf-8") as _fh:
            _fh.write(
                json.dumps(
                    {
                        "sessionId": "d3edd5",
                        "runId": "thin-path",
                        "hypothesisId": "B",
                        "location": "seat_agent.py:board_want",
                        "message": "seat_reads_board_want",
                        "data": {
                            "instance_id": instance_id,
                            "want": out["want"],
                            "board_source": _src,
                            "want_doctrine": _doc,
                            "action": asg.get("action"),
                            "hands_off": asg.get("hands_off"),
                        },
                        "timestamp": int(_time.time() * 1000),
                    },
                    default=str,
                )
                + "\n"
            )
    except Exception:
        pass
    # #endregion
    return out


def _live_session(instance_id: str, *, root: Path) -> dict[str, Any]:
    from .farm_loop import lock_audio_still_capturing
    from .locks import get_lock

    lock = get_lock("streamers", instance_id, root=root)
    sid = str((lock or {}).get("session_id") or "")
    recording = bool(sid) and not sid.startswith("starting_")
    audio = lock_audio_still_capturing(lock, root)
    capturing = bool(audio.get("capturing"))
    return {
        "lock": lock,
        "session_id": sid or None,
        "recording": recording,
        "audio_ok": capturing,
        "audio_why": audio.get("why") or audio.get("error"),
        # Lock alone is not a live take — stopped audio must not green-hold.
        "tape_ok": bool(lock) and capturing and not sid.startswith("starting_"),
    }


def _reclaim_dead_audio_lock(
    instance_id: str,
    live: dict[str, Any],
    *,
    root: Path,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    """Drop a named lock whose capture audio is already stopped.

    Stamp+session used to green-hold forever while ``audio_state:stopped``.
    """
    sid = str(live.get("session_id") or "")
    if not sid or sid.startswith("starting_") or live.get("tape_ok"):
        return {"ok": True, "skipped": True}
    lock = live.get("lock") if isinstance(live.get("lock"), dict) else {}
    stopped: dict[str, Any] = {"ok": True, "skipped": True}
    try:
        from .farm_ops import stop_job_capture

        stopped = stop_job_capture(
            {
                "session_id": sid,
                "instance_id": instance_id,
                "pid": lock.get("holder_pid"),
            },
            root=root,
            reason="dead_audio_reclaim",
        )
    except Exception as exc:  # noqa: BLE001
        stopped = {"ok": False, "error": str(exc)}
    try:
        from .locks import release

        release("streamers", instance_id, root=root)
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "dead_audio_release", "ok": False, "error": str(exc)})
    try:
        from .heartbeat_fix import clear_verified_channel

        clear_verified_channel(instance_id, root=root, why="dead_audio_reclaim")
    except Exception:
        pass
    row = {
        "step": "dead_audio_reclaim",
        "ok": True,
        "was_session": sid,
        "audio_why": live.get("audio_why"),
        "stop": {
            k: stopped.get(k)
            for k in ("ok", "killed_pids", "error", "reason", "skipped")
            if stopped.get(k) is not None
        },
    }
    steps.append(row)
    return row


def _on_want(
    instance_id: str,
    want: str,
    session_id: str | None,
    *,
    root: Path,
) -> bool:
    """True when this session carries a proven stamp for WANT.

    Session labels alone do not count — a tape named FOX can still be CBS.
    Fullscreen often has no UI text; the stamp is the hold gate after prove.
    """
    if not want or want in FILLER:
        return False
    from .heartbeat_fix import read_verified_channel

    v = read_verified_channel(instance_id, root=root, session_id=session_id)
    stamped_sid = str(v.get("verified_session_id") or "")
    stamped_ch = str(v.get("verified_channel_id") or "").upper()
    if session_id and stamped_sid == str(session_id) and stamped_ch == want.upper():
        return True
    return False


def _identity_from_opened(opened: dict[str, Any] | None) -> dict[str, Any]:
    """Pull glass fields from a guide-walk result."""
    src = opened if isinstance(opened, dict) else {}
    out: dict[str, Any] = {}
    for k in (
        "selected_title",
        "program_title",
        "program_key",
        "network",
        "calls",
        "local_network",
        "local_calls",
        "local_market",
        "ui_kind",
        "channel_id",
        "channel_title",
    ):
        if src.get(k) is not None:
            out[k] = src.get(k)
    return out


def _prove_want(
    instance_id: str,
    want: str,
    *,
    root: Path,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Live chrome must match board want. Session labels do not count."""
    from .heartbeat_fix import _load_state
    from .recording_schedule import live_identity_matches_channel

    want_u = str(want or "").upper().strip()
    if want_u in FILLER or not want_u:
        return {"ok": True, "why": "filler_want", "blob": "", "identity": {}}
    row = dict((_load_state(root).get("instances") or {}).get(instance_id) or {})
    opened = _identity_from_opened(identity) or {}
    # Fresh open title must win over stale heartbeat network/calls (e.g. old
    # NBC WVTM stamp blocking a new CBS local open → local_net_mismatch).
    if opened.get("selected_title") or opened.get("channel_title"):
        for stale in (
            "local_network",
            "local_calls",
            "network",
            "calls",
            "program_title",
            "program_key",
            "local_market",
        ):
            if stale not in opened:
                row.pop(stale, None)
    for k, v in opened.items():
        row[k] = v
    match = live_identity_matches_channel(row, want_u)
    kept = _identity_from_opened(row)
    return {
        "ok": bool(match.get("ok")),
        "why": match.get("why"),
        "blob": (match.get("blob") or "")[:160],
        "identity": kept,
    }


# True capture surface — windowed chrome is not done.
CAPTURE_PLACES = frozenset(
    {"player", "player_or_blank", "player_fullscreen"}
)
# Broader "player-ish" (legacy); do not use for hold/success gates.
PLAYER_PLACES = frozenset(
    {*CAPTURE_PLACES, "player_chrome"}
)
GUIDE_PLACES = frozenset(
    {"section_grid", "guide", "guide_rail", "guide_like", "tiny_preview"}
)
WINDOWED_PLACES = frozenset(
    {
        *GUIDE_PLACES,
        "player_chrome",
        "search_ui",
        "search_hub",
        "section_list",
    }
)

# After beachball exhaust on a local, cool down before another full retune storm.
LOCAL_RETUNE_COOLDOWN_S = 180.0
# First failed open (after escape) must force-relaunch — waiting for a second
# desk minute left both seats open_failed all morning after the 06:10 reboot.
OPEN_FAIL_ESCALATE_N = 1


def _is_local_flagship(channel_id: str | None) -> bool:
    cid = str(channel_id or "").upper()
    return bool(cid) and cid.endswith("_LOCAL_FLAGSHIP")


def _fungible_local(channel_id: str | None, *, roi_band: str | None = None) -> bool:
    """CBS/NBC/ABC/FOX morning news fills are interchangeable for settle."""
    try:
        from .demand_sessions import is_fungible_local

        return bool(is_fungible_local(channel_id, roi_band=roi_band))
    except Exception:
        return _is_local_flagship(channel_id)


def _retune_cooldown_path(root: Path, instance_id: str) -> Path:
    d = farm_dir(root) / "seat_phases"
    d.mkdir(parents=True, exist_ok=True)
    safe = str(instance_id or "unknown").replace("/", "_").replace("\\", "_")
    return d / f"{safe}.retune_cooldown.json"


def _set_retune_cooldown(
    instance_id: str,
    *,
    root: Path,
    want: str,
    reason: str,
    seconds: float = LOCAL_RETUNE_COOLDOWN_S,
) -> None:
    path = _retune_cooldown_path(root, instance_id)
    row = {
        "instance_id": instance_id,
        "want": want,
        "reason": reason,
        "until_unix": time.time() + max(30.0, float(seconds)),
        "updated_utc": _now_iso(),
    }
    path.write_text(json.dumps(row, indent=2), encoding="utf-8")


def _retune_cooldown(
    instance_id: str, *, root: Path, want: str | None = None
) -> dict[str, Any] | None:
    path = _retune_cooldown_path(root, instance_id)
    if not path.is_file():
        return None
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(row, dict):
        return None
    # Board cutover to a new channel clears the old open-hold.
    if want and str(row.get("want") or "").upper() != str(want).upper():
        _clear_retune_cooldown(instance_id, root=root)
        try:
            from .desk_freeze import clear_schedule_open_fails

            clear_schedule_open_fails(instance_id, root=root)
        except Exception:
            pass
        return None
    until = float(row.get("until_unix") or 0)
    if until <= time.time():
        try:
            path.unlink(missing_ok=True)
        except TypeError:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
        return None
    row["remaining_s"] = round(until - time.time(), 1)
    return row


def _arm_open_hold(
    instance_id: str,
    *,
    root: Path,
    want: str,
    reason: str,
) -> None:
    """One miss stops the seat. The next minute sees the hold and does not open."""
    _set_retune_cooldown(instance_id, root=root, want=want, reason=reason)
    try:
        from .desk_freeze import arm_schedule_open_cooldown

        arm_schedule_open_cooldown(
            instance_id, root=root, seconds=LOCAL_RETUNE_COOLDOWN_S
        )
    except Exception:
        pass


def _open_hold_reason(
    instance_id: str, *, root: Path, want: str | None = None
) -> str | None:
    """Active hold: do not open another channel.

    ``local_retune_cooldown`` still allows one fullscreen press on the
    row already on screen. A guide with a moving preview is not a reason
    to sit there. A new schedule want clears the hold.
    """
    cool = _retune_cooldown(instance_id, root=root, want=want)
    if cool:
        return "local_retune_cooldown"
    try:
        from .ui_dump import guide_blocked_by_dump

        dump_gate = guide_blocked_by_dump(instance_id, root=root)
        if dump_gate.get("blocked"):
            return "dump_sick_hold"
    except Exception:
        pass
    try:
        from .desk_freeze import recover_allowed

        gate = recover_allowed(instance_id, root=root)
        why = str(gate.get("why") or "")
        if (
            why.startswith("storm_hold")
            or why == "storm_yield_frozen"
            or why.startswith("schedule_open_cooldown")
            or why.startswith("recover_cooldown")
        ):
            return why
    except Exception:
        pass
    return None


def _clear_retune_cooldown(instance_id: str, *, root: Path) -> None:
    path = _retune_cooldown_path(root, instance_id)
    try:
        path.unlink(missing_ok=True)
    except TypeError:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _proven_player_place(place: str, *, local: bool = False) -> bool:
    """Fullscreen / blank player only. Windowed chrome is not proven."""
    del local
    return str(place or "") in CAPTURE_PLACES


def _needs_fullscreen(place: str) -> bool:
    """Guide / section / tiny-preview / player_chrome still need a FS punch."""
    return str(place or "") in WINDOWED_PLACES


SILENT_PLACES = frozenset(
    {
        "dump_dead",
        "unknown",
        "player",
        "player_or_blank",
        "player_chrome",
        "player_fullscreen",
    }
)


def _guide_chrome_visible(probe: dict[str, Any]) -> bool:
    """True when the guide (or home) has text we can tap."""
    place = str(probe.get("place") or "")
    if place in {"bluestacks_home", "home", "launcher"}:
        return True
    texts = [
        str(t)
        for t in (
            probe.get("texts")
            or probe.get("texts_head")
            or ((probe.get("obs") or {}).get("texts") if isinstance(probe.get("obs"), dict) else None)
            or []
        )
    ]
    markers = (
        "All channels",
        "Favorites",
        "US NEWS",
        "US SPORTS",
        "US ENTERTAINMENT",
        "US MOVIES",
        "TV guide",
    )
    if any(m in texts for m in markers):
        return True
    if any(t.startswith("US:") for t in texts):
        return True
    return bool(place in GUIDE_PLACES and texts)


def _reveal_guide_once(instance_id: str, *, root: Path) -> dict[str, Any]:
    """One Back from a silent fullscreen, then re-read. Never relaunch here."""
    from .instances import get_instance
    from .streamers_nav import atom_back, observe

    inst = get_instance(instance_id, root=root)
    atom_back(inst)
    time.sleep(0.9)
    obs = observe(
        inst,
        root=root,
        traj_id=f"seat_{instance_id}",
        step=1,
        tag="reveal_guide",
    )
    place = str(obs.get("place") or "")
    return {
        "ok": True,
        "place": place,
        "player": place in PLAYER_PLACES,
        "guide": place in GUIDE_PLACES,
        "texts_head": list(obs.get("texts_head") or [])[:12],
        "texts": list(obs.get("texts") or []),
        "obs": obs,
    }


def _ensure_adb(instance_id: str, *, root: Path) -> dict[str, Any]:
    """Atomic: ADB must answer before any nav punch."""
    try:
        from .instances import connect_adb, get_instance, wait_for_adb

        inst = get_instance(instance_id, root=root)
        ok, out = connect_adb(inst)
        ready = wait_for_adb(inst, seconds=12.0) if ok else False
        return {"ok": bool(ready), "connect": out, "ready": ready}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _ensure_engine_adb(instance_id: str, *, root: Path) -> dict[str, Any]:
    """ADB dead → launch BlueStacks once, then re-probe (desk is not the only boot).

    A player whose window and ADB port are both gone is booted here, before
    the channel walk. A stuck ``starting_`` capture is released first so the
    launch is not refused. A tape that is still capturing is not stopped, and
    a second boot waits out the cooldown instead of powering the box again.
    """
    adb_st = _ensure_adb(instance_id, root=root)
    if adb_st.get("ok"):
        return {**adb_st, "launched": False}
    engine = "unknown"
    try:
        from .engine_boot import boot_dead_player

        boot = boot_dead_player(instance_id, root=root)
        engine = str(boot.get("action") or "unknown")
    except Exception as exc:  # noqa: BLE001
        boot = {"action": "unknown", "error": str(exc)}
        engine = "unknown"
    if engine in {"leave_tape", "cooldown"}:
        return {
            **adb_st,
            "ok": False,
            "ready": False,
            "launched": False,
            "engine": engine,
            "error": engine,
        }
    try:
        from .instances import get_instance, launch_bluestacks, wait_for_adb

        inst = get_instance(instance_id, root=root)
        launched = launch_bluestacks(inst, launch_app=True)
        ready = bool(wait_for_adb(inst, seconds=45.0))
        return {
            "ok": ready,
            "ready": ready,
            "launched": True,
            "engine": engine,
            "launch": launched,
            "connect": adb_st.get("connect"),
            "error": None if ready else (adb_st.get("error") or "adb_dead_after_launch"),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            **adb_st,
            "ok": False,
            "launched": False,
            "engine": engine,
            "launch_error": str(exc),
        }


def _streamers_focus_line(instance_id: str, *, root: Path) -> str:
    """Return dumpsys window focus line (empty if ADB fails)."""
    try:
        from .instances import adb, get_instance

        inst = get_instance(instance_id, root=root)
        code, out = adb(inst, ["shell", "dumpsys", "window"], timeout=20)
        if code != 0:
            return ""
        for line in (out or "").splitlines():
            if "mCurrentFocus=" in line:
                return line.strip()
    except Exception:
        return ""
    return ""


def _ensure_streamers_foreground(
    instance_id: str, *, root: Path, probe: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Atomic: leave BlueStacks home / launcher for Streamers before nav."""
    probe = probe or _probe_ui(instance_id, root=root)
    place = str(probe.get("place") or "")
    texts = [str(t) for t in (probe.get("texts_head") or [])]
    joined = " | ".join(texts).upper()
    on_home = place in {"bluestacks_home", "home", "launcher"} or any(
        x in joined for x in ("POPULAR GAMES", "SEARCH FOR GAMES", "GAMES TO PLAY")
    )
    # dump_dead / unknown used to mean "already Streamers" — after reboot the
    # focus is often BlueStacks home with an empty a11y tree. Check focus.
    focus = ""
    if not on_home and place in {"dump_dead", "unknown", ""}:
        focus = _streamers_focus_line(instance_id, root=root)
        if focus and "ar.tvplayer.tv" not in focus:
            on_home = True
    if not on_home:
        return {
            "ok": True,
            "action": "already_streamers",
            "place": place,
            "focus": focus or None,
        }
    try:
        from .instances import adb, get_instance

        inst = get_instance(instance_id, root=root)
        adb(
            inst,
            [
                "shell",
                "monkey",
                "-p",
                "ar.tvplayer.tv",
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
        )
        time.sleep(3.5)
        after = _probe_ui(instance_id, root=root)
        place2 = str(after.get("place") or "")
        focus2 = _streamers_focus_line(instance_id, root=root)
        still_home = place2 in {"bluestacks_home", "home", "launcher"} or (
            bool(focus2) and "ar.tvplayer.tv" not in focus2
        )
        return {
            "ok": not still_home,
            "action": "relaunch_streamers",
            "place": place2,
            "was": place,
            "focus": focus2 or focus or None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "action": "relaunch_failed", "error": str(exc)}


def _probe_ui(instance_id: str, *, root: Path) -> dict[str, Any]:
    """Atomic: classify place + whether we look like fullscreen player."""
    try:
        from .instances import get_instance
        from .streamers_nav import observe

        inst = get_instance(instance_id, root=root)
        obs = observe(
            inst,
            root=root,
            traj_id=f"seat_{instance_id}",
            step=0,
            tag="seat_probe",
        )
        place = str(obs.get("place") or "")
        return {
            "ok": True,
            "place": place,
            "player": place in PLAYER_PLACES,
            "guide": place in GUIDE_PLACES,
            "dump_ok": obs.get("dump_ok"),
            "texts_head": list(obs.get("texts_head") or [])[:12],
            "obs": obs,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "place": "unknown", "player": False, "guide": False, "error": str(exc)}


def _match_label_for_want(want: str) -> str | None:
    """Human row label for double-tap / rematchimize."""
    try:
        from .streamers_open import get_shortcut

        row = get_shortcut(want)
        title = str((row or {}).get("channel_title") or "").strip()
        if title:
            return title
    except Exception:
        pass
    # Common national linear fallbacks.
    aliases = {
        "FOX_NEWS_US": "US: FOX NEWS",
        "CNN_US": "US: CNN",
        "ESPN_US": "US: ESPN",
        "ESPN2_US": "US: ESPN 2",
        "TNT_US": "US: TNT",
        "ABC_LOCAL_FLAGSHIP": "LAT: ABC",
        "NBC_LOCAL_FLAGSHIP": "LAT: NBC",
        "CBS_LOCAL_FLAGSHIP": "LAT: CBS",
        "FOX_LOCAL_FLAGSHIP": "LAT: FOX",
    }
    return aliases.get(want.upper())


def ensure_fullscreen(
    instance_id: str,
    *,
    want: str | None = None,
    root: Path | None = None,
    probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomic: leave guide/tiny-preview for fullscreen player of WANT.

    Beachball subroutine — safe to call whenever UI drifted off capture.
    """
    root = ensure_data_layout(root)
    probe = probe or _probe_ui(instance_id, root=root)
    place0 = str(probe.get("place") or "")
    if place0 in CAPTURE_PLACES:
        return {"ok": True, "action": "already_player", "place": place0}
    try:
        from .instances import get_instance
        from .streamers_nav import atom_double_open_channel, atom_rematchimize, observe

        inst = get_instance(instance_id, root=root)
        label = _match_label_for_want(str(want or "")) if want else None
        obs = probe.get("obs") if isinstance(probe.get("obs"), dict) else None
        punch = atom_double_open_channel(inst, obs, match=label)
        after = observe(
            inst, root=root, traj_id=f"seat_fs_{instance_id}", step=1, tag="post_punch"
        )
        place = str(after.get("place") or "")
        if place in CAPTURE_PLACES:
            return {
                "ok": True,
                "action": "double_open",
                "place": place,
                "punch": {k: punch.get(k) for k in ("ok", "xy", "fallback") if punch.get(k) is not None},
            }
        rem = atom_rematchimize(inst, match=label)
        after2 = observe(
            inst, root=root, traj_id=f"seat_fs_{instance_id}", step=2, tag="post_rematch"
        )
        place2 = str(after2.get("place") or "")
        return {
            "ok": place2 in CAPTURE_PLACES,
            "action": "rematchimize",
            "place": place2,
            "punch": punch,
            "rematchimize": {k: rem.get(k) for k in ("ok", "lesson") if rem.get(k) is not None},
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "action": "ensure_fullscreen_failed", "error": str(exc)}


def _escape_stuck_open_chrome(
    instance_id: str, *, root: Path, place: str
) -> dict[str, Any]:
    """Leave a stuck section/guide so the next open is not the same miss."""
    from .instances import get_instance
    from .streamers_nav import atom_back, observe

    inst = get_instance(instance_id, root=root)
    backs = 2 if str(place or "") in {"section_grid", "section_list"} else 1
    last_place = str(place or "")
    for i in range(backs):
        atom_back(inst)
        time.sleep(0.8)
        obs = observe(
            inst,
            root=root,
            traj_id=f"seat_escape_{instance_id}",
            step=i + 1,
            tag="escape_open",
        )
        last_place = str(obs.get("place") or "")
        if last_place in {"bluestacks_home", "home", "launcher"}:
            # Extra Back exits Streamers — put it back before the next open.
            relaunched = _ensure_streamers_foreground(
                instance_id, root=root, probe={"place": last_place, "texts_head": []}
            )
            last_place = str(relaunched.get("place") or last_place)
            break
        if last_place not in WINDOWED_PLACES and last_place not in {
            "section_grid",
            "section_list",
        }:
            break
    return {
        "ok": True,
        "action": "escape_stuck_chrome",
        "backs": backs,
        "place": last_place,
        "was": place,
    }


def _force_relaunch_streamers(instance_id: str, *, root: Path) -> dict[str, Any]:
    """Hard Streamers relaunch — used after repeated open_failed on section grid."""
    try:
        from .instances import adb, get_instance

        inst = get_instance(instance_id, root=root)
        # force-stop + MainActivity: monkey alone resumes the last tuned
        # channel/event and leaves open stuck on the same section grid.
        adb(inst, ["shell", "am", "force-stop", "ar.tvplayer.tv"], timeout=20)
        time.sleep(1.0)
        adb(
            inst,
            ["shell", "am", "start", "-n", "ar.tvplayer.tv/.ui.MainActivity"],
            timeout=20,
        )
        time.sleep(4.0)
        after = _probe_ui(instance_id, root=root)
        place = str(after.get("place") or "")
        return {
            "ok": place not in {"bluestacks_home", "home", "launcher"},
            "action": "force_relaunch_streamers",
            "place": place,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "action": "force_relaunch_streamers", "error": str(exc)}


def _schedule_open_fail_n(instance_id: str, *, root: Path) -> int:
    try:
        from .desk_freeze import schedule_open_fail_n

        return int(schedule_open_fail_n(instance_id, root=root) or 0)
    except Exception:
        return 0


def _stamp_cutover(
    instance_id: str,
    want: str,
    *,
    root: Path,
    steps: list[dict[str, Any]],
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stamp only when session_id embeds want. Named want on ON_AIR filler → cut over tape."""
    out: dict[str, Any] = {"ok": False}
    try:
        from .heartbeat_fix import stamp_verified_channel
        from .locks import get_lock
        from .recording_schedule import session_id_matches_channel

        want_u = str(want or "").upper()
        named = bool(want_u) and want_u not in FILLER
        idn = _identity_from_opened(identity)
        new_sid = ""
        for _ in range(8):
            new_lock = get_lock("streamers", instance_id, root=root) or {}
            new_sid = str(new_lock.get("session_id") or "")
            if new_sid and not new_sid.startswith("starting_"):
                break
            time.sleep(0.4)
        if not new_sid or new_sid.startswith("starting_"):
            steps.append(
                {
                    "step": "stamp_session",
                    "ok": False,
                    "error": "session_id_not_ready",
                    "session_id": new_sid or None,
                }
            )
            return {**out, "error": "session_id_not_ready"}
        # Refuse lying stamps: named want must not ride ON_AIR_CONTINUE sessions.
        if named and not session_id_matches_channel(new_sid, want_u):
            steps.append(
                {
                    "step": "stamp_refused_filler",
                    "ok": False,
                    "session_id": new_sid,
                    "channel_id": want_u,
                    "why": "named_want_on_on_air_session",
                }
            )
            # Only cut over to a named session label when glass already matches.
            from .heartbeat_fix import _load_state
            from .recording_schedule import live_identity_matches_channel

            row = dict(
                (_load_state(root).get("instances") or {}).get(instance_id) or {}
            )
            row.update(idn)
            glass = live_identity_matches_channel(row, want_u)
            if glass.get("ok"):
                cut = _cutover_named_tape(
                    instance_id,
                    want_u,
                    root=root,
                    steps=steps,
                    identity=idn,
                )
                return {**out, **cut, "refused_filler_stamp": True}
            steps.append(
                {
                    "step": "cutover_refused_wrong_glass",
                    "ok": False,
                    "why": glass.get("why"),
                    "blob": (glass.get("blob") or "")[:120],
                }
            )
            return {
                **out,
                "refused_filler_stamp": True,
                "error": "wrong_glass_no_named_cutover",
                "match": glass,
            }
        stamped = stamp_verified_channel(
            instance_id,
            want_u,
            root=root,
            via="seat_agent_cutover",
            session_id=new_sid,
            identity=idn or None,
            require_identity=True,
        )
        if not stamped.get("ok"):
            steps.append(
                {
                    "step": "stamp_session",
                    "ok": False,
                    "error": stamped.get("reason") or "stamp_refused",
                    "session_id": new_sid,
                    "channel_id": want_u,
                    "match": stamped.get("match"),
                }
            )
            return {**out, "error": stamped.get("reason") or "stamp_refused"}
        steps.append(
            {
                "step": "stamp_session",
                "ok": True,
                "session_id": new_sid,
                "channel_id": want_u,
            }
        )
        return {"ok": True, "session_id": new_sid, "channel_id": want_u}
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "stamp_session", "ok": False, "error": str(exc)})
        return {**out, "error": str(exc)}


def _cutover_named_tape(
    instance_id: str,
    want: str,
    *,
    root: Path,
    steps: list[dict[str, Any]],
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep a live tape. Start one only when this seat has no capture."""
    try:
        from .farm_loop import start_on_air_record
        from .locks import get_lock

        idn = _identity_from_opened(identity)
        lock = get_lock("streamers", instance_id, root=root) or {}
        sid = str(lock.get("session_id") or "")
        if sid and not sid.startswith("starting_"):
            steps.append(
                {
                    "step": "cutover_keep_tape",
                    "ok": True,
                    "session_id": sid,
                    "reason": "leave_recording",
                }
            )
            return {
                "ok": True,
                "session_id": sid,
                "kept": True,
                "channel_id": want,
            }
        started = start_on_air_record(
            instance_id=instance_id,
            channel_id=want,
            minutes=30.0,
            detach=True,
            root=root,
            skip_off_air_gate=True,
        )
        steps.append(
            {
                "step": "cutover_start_named",
                "ok": bool(started.get("ok")),
                "channel_id": want,
                "pid": started.get("pid"),
                "session_id": started.get("session_id"),
                "error": started.get("error"),
            }
        )
        if not started.get("ok"):
            return {"ok": False, "error": started.get("error") or "cutover_start_failed"}
        # Stamp only after named session exists + glass already proved.
        new_sid = str(started.get("session_id") or "")
        if not new_sid:
            for _ in range(8):
                time.sleep(0.4)
                new_sid = str(
                    (get_lock("streamers", instance_id, root=root) or {}).get(
                        "session_id"
                    )
                    or ""
                )
                if new_sid and not new_sid.startswith("starting_"):
                    break
        from .heartbeat_fix import stamp_verified_channel
        from .recording_schedule import session_id_matches_channel

        if new_sid and session_id_matches_channel(new_sid, want):
            stamped = stamp_verified_channel(
                instance_id,
                want,
                root=root,
                via="seat_agent_named_cutover",
                session_id=new_sid,
                identity=idn or None,
                require_identity=True,
            )
            if not stamped.get("ok"):
                steps.append(
                    {
                        "step": "stamp_session",
                        "ok": False,
                        "error": stamped.get("reason") or "stamp_refused",
                        "session_id": new_sid,
                        "channel_id": want,
                        "match": stamped.get("match"),
                    }
                )
                return {
                    "ok": False,
                    "error": stamped.get("reason") or "stamp_refused",
                    "session_id": new_sid,
                }
            steps.append(
                {
                    "step": "stamp_session",
                    "ok": True,
                    "session_id": new_sid,
                    "channel_id": want,
                }
            )
            return {"ok": True, "session_id": new_sid, "channel_id": want}
        steps.append(
            {
                "step": "stamp_session",
                "ok": False,
                "error": "named_session_not_ready",
                "session_id": new_sid or None,
            }
        )
        return {"ok": False, "error": "named_session_not_ready", "session_id": new_sid}
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "cutover_named_tape", "ok": False, "error": str(exc)})
        return {"ok": False, "error": str(exc)}


def _retune_want(
    instance_id: str,
    want: str,
    *,
    root: Path,
    minutes: float,
    steps: list[dict[str, Any]],
    why: str = "schedule_retune",
) -> dict[str, Any]:
    """Open the assigned channel. Prior tape stays until this returns ok.

    A fullscreen picture for this same channel stays up. The guide opens
    only when the schedule names a different channel.
    Silent fullscreen → one Back → open only when guide text is visible.
    Stuck section_grid / guide open misses escalate: escape chrome → retry;
    after repeated fails, force-relaunch Streamers once, then arm open hold.
    """
    del minutes
    from .schedule_walk import playback_hold

    held = playback_hold(instance_id, want, root=root)
    if held:
        steps.append(
            {
                "step": "playback_hold",
                "ok": held.get("ok"),
                "reason": held.get("reason"),
                "chosen": held.get("chosen"),
            }
        )
        return held
    write_phase(
        instance_id,
        phase="opening",
        want=want,
        prior_session=(_live_session(instance_id, root=root) or {}).get("session_id"),
        root=root,
    )
    probe = _probe_ui(instance_id, root=root)
    place = str(probe.get("place") or "")
    if place in SILENT_PLACES or not _guide_chrome_visible(probe):
        revealed = _reveal_guide_once(instance_id, root=root)
        steps.append(
            {
                "step": "reveal_guide",
                "ok": True,
                "place": revealed.get("place"),
                "texts_head": revealed.get("texts_head"),
            }
        )
        probe = revealed
        place = str(probe.get("place") or "")
    if not _guide_chrome_visible(probe):
        steps.append(
            {
                "step": "open",
                "ok": False,
                "skipped": True,
                "reason": "awaiting_guide_text",
                "place": place,
                "why": why,
            }
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "awaiting_guide_text",
            "opened": {},
            "place": place,
        }

    from .schedule_walk import open_assigned

    def _try_open(tag: str) -> tuple[bool, dict[str, Any], Any]:
        try:
            opened_row = open_assigned(instance_id, want, root=root)
        except Exception as exc:  # noqa: BLE001
            opened_row = {"ok": False, "error": str(exc), "skipped": False}
        ok_row = bool(opened_row.get("ok")) and not opened_row.get("skipped")
        reason_row = opened_row.get("reason") or opened_row.get("error")
        steps.append(
            {
                "step": "open",
                "ok": ok_row,
                "skipped": opened_row.get("skipped"),
                "reason": reason_row,
                "why": tag,
                "place": place,
            }
        )
        return ok_row, opened_row, reason_row

    ok, opened, reason = _try_open(why)
    if not ok and place in WINDOWED_PLACES:
        escaped = _escape_stuck_open_chrome(instance_id, root=root, place=place)
        steps.append(
            {
                "step": "escape_stuck_chrome",
                **{
                    k: escaped.get(k)
                    for k in ("ok", "action", "place", "was", "backs", "error")
                    if escaped.get(k) is not None
                },
            }
        )
        place = str(escaped.get("place") or place)
        probe = _probe_ui(instance_id, root=root)
        if _guide_chrome_visible(probe) or place in WINDOWED_PLACES:
            ok, opened, reason = _try_open(f"{why}_after_escape")
            place = str(probe.get("place") or place)

    prior_fails = _schedule_open_fail_n(instance_id, root=root)
    if not ok and prior_fails + 1 >= OPEN_FAIL_ESCALATE_N:
        relaunch = _force_relaunch_streamers(instance_id, root=root)
        steps.append(
            {
                "step": "force_relaunch_streamers",
                **{
                    k: relaunch.get(k)
                    for k in ("ok", "action", "place", "error")
                    if relaunch.get(k) is not None
                },
            }
        )
        place = str(relaunch.get("place") or place)
        # Monkey/force-stop resumes the last channel — leave player for guide
        # before the next open, or we sit forever on open_failed.
        probe = _probe_ui(instance_id, root=root)
        if not _guide_chrome_visible(probe):
            revealed = _reveal_guide_once(instance_id, root=root)
            steps.append(
                {
                    "step": "reveal_guide",
                    "ok": True,
                    "place": revealed.get("place"),
                    "why": "after_relaunch",
                    "texts_head": revealed.get("texts_head"),
                }
            )
            probe = revealed
            place = str(probe.get("place") or place)
        if _guide_chrome_visible(probe) or place in WINDOWED_PLACES:
            ok, opened, reason = _try_open(f"{why}_after_relaunch")
            place = str(probe.get("place") or place)

    if ok:
        try:
            from .desk_freeze import clear_schedule_open_fails

            clear_schedule_open_fails(instance_id, root=root)
        except Exception:
            pass
        _clear_retune_cooldown(instance_id, root=root)
    else:
        _arm_open_hold(
            instance_id,
            root=root,
            want=want,
            reason=str(reason or "open_failed"),
        )

    return {
        "ok": ok,
        "skipped": bool(opened.get("skipped")) if isinstance(opened, dict) else False,
        "reason": reason,
        "opened": opened if isinstance(opened, dict) else {},
        "place": place,
    }


def reconcile_seat(
    instance_id: str,
    *,
    root: Path | None = None,
    minutes: float = 20.0,
    want_record: bool = True,
    allow_freeze_restart: bool = True,
    max_recover_attempts: int = 1,
) -> dict[str, Any]:
    """One path. Hold only with a proven stamp for this session.

    Otherwise: open → prove chrome = want → fullscreen → stamp / cutover.
    Prior tape may keep rolling on failure; schedule success requires prove.
    Returns action: hold | retuned | failed | skipped.
    """
    root = ensure_data_layout(root)
    steps: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    want_info = board_want(instance_id, root=root)
    want = str(want_info.get("want") or "")
    named = bool(want_info.get("named"))

    def _timed(row: dict[str, Any]) -> dict[str, Any]:
        row = dict(row)
        row.setdefault("elapsed_s", round(time.perf_counter() - t0, 3))
        return row

    # Do not hold a seat_agent lease across restart_frozen_take — that helper
    # owns its own lease and would release ours mid-cutover. Only refuse if
    # another PID already holds the box. Hung schedule_retune leases get reclaimed.
    try:
        from .pipeline_lease import lease_held, reclaim_hung_lease

        held = lease_held(instance_id, root=root)
        if held.get("held") and int(held.get("pid") or 0) not in {0, os.getpid()}:
            stolen = reclaim_hung_lease(instance_id, root=root, max_age_s=60.0)
            steps.append(
                {
                    "step": "lease_reclaim",
                    "ok": bool(stolen.get("reclaimed")),
                    **{k: stolen.get(k) for k in ("why", "age_s", "purpose", "was_pid")},
                }
            )
            held = lease_held(instance_id, root=root)
        if held.get("held") and int(held.get("pid") or 0) not in {0, os.getpid()}:
            return _timed(
                {
                    "ok": False,
                    "skipped": True,
                    "action": "skipped",
                    "reason": "lease_held",
                    "instance_id": instance_id,
                    "want": want or None,
                    "lease": held,
                    "steps": steps,
                }
            )
        steps.append({"step": "lease_clear", "ok": True})
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "lease_clear", "ok": False, "error": str(exc)})

    try:
        adb_st = _ensure_engine_adb(instance_id, root=root)
        steps.append(
            {
                "step": "adb",
                **{
                    k: adb_st.get(k)
                    for k in ("ok", "ready", "error", "launched", "launch_error", "engine")
                    if adb_st.get(k) is not None
                },
            }
        )
        if not adb_st.get("ok"):
            return _timed({
                "ok": False,
                "action": "failed",
                "reason": "adb_dead",
                "instance_id": instance_id,
                "want": want or None,
                "steps": steps,
            }
            )

        home = _ensure_streamers_foreground(instance_id, root=root)
        steps.append(
            {
                "step": "streamers_fg",
                **{k: home.get(k) for k in ("ok", "action", "place", "error", "was")},
            }
        )

        live = _live_session(instance_id, root=root)
        steps.append(
            {
                "step": "observe",
                "tape_ok": live.get("tape_ok"),
                "session_id": live.get("session_id"),
                "audio_why": live.get("audio_why"),
                "want": want or None,
                "named": named,
            }
        )
        # Named lock + stopped audio is not a live take — reclaim before hold.
        if live.get("session_id") and not live.get("tape_ok"):
            _reclaim_dead_audio_lock(instance_id, live, root=root, steps=steps)
            live = _live_session(instance_id, root=root)
            steps.append(
                {
                    "step": "observe_after_dead_audio",
                    "tape_ok": live.get("tape_ok"),
                    "session_id": live.get("session_id"),
                }
            )

        # 6am–2am: record what is on screen before any channel walk.
        if want_record and not live.get("tape_ok"):
            try:
                from .farm_loop import start_on_air_record

                started = start_on_air_record(
                    instance_id=instance_id,
                    channel_id="ON_AIR_CONTINUE",
                    minutes=minutes,
                    detach=True,
                    root=root,
                    skip_off_air_gate=True,
                )
                steps.append(
                    {
                        "step": "record_default",
                        "ok": bool(started.get("ok")),
                        "error": started.get("error"),
                        "session_id": started.get("session_id"),
                    }
                )
                if started.get("ok"):
                    live = _live_session(instance_id, root=root)
            except Exception as exc:  # noqa: BLE001
                steps.append(
                    {"step": "record_default", "ok": False, "error": str(exc)}
                )

        # Stamp is stale when the board names a different channel.
        try:
            from .heartbeat_fix import clear_verified_channel, read_verified_channel

            v = read_verified_channel(instance_id, root=root)
            vc = str(v.get("verified_channel_id") or "").upper()
            if vc and named and vc != want:
                clear_verified_channel(
                    instance_id, root=root, why=f"board_changed:{vc}->{want}"
                )
                steps.append(
                    {"step": "clear_stale_stamp", "ok": True, "was": vc, "want": want}
                )
            elif vc and not live.get("session_id"):
                # Orphan stamp with no live take must not green-hold a dead seat.
                clear_verified_channel(
                    instance_id, root=root, why="no_live_session"
                )
                steps.append(
                    {"step": "clear_orphan_stamp", "ok": True, "was": vc}
                )
            elif vc and live.get("session_id") and v.get("verified_session_id"):
                if str(v.get("verified_session_id")) != str(live.get("session_id")):
                    clear_verified_channel(
                        instance_id, root=root, why="session_mismatch"
                    )
                    steps.append({"step": "clear_session_mismatch_stamp", "ok": True})
            # #region agent log
            try:
                from pathlib import Path as _P
                import time as _time

                _dbg = _P(r"c:\Users\faceo\Projects\ohush\.cursor\debug-d3edd5.log")
                with _dbg.open("a", encoding="utf-8") as _fh:
                    _fh.write(
                        json.dumps(
                            {
                                "sessionId": "d3edd5",
                                "runId": "thin-path",
                                "hypothesisId": "C",
                                "location": "seat_agent.py:stamp_hygiene",
                                "message": "stamp_vs_want",
                                "data": {
                                    "instance_id": instance_id,
                                    "want": want,
                                    "stamp": vc or None,
                                    "live_sid": live.get("session_id"),
                                    "tape_ok": bool(live.get("tape_ok")),
                                },
                                "timestamp": int(_time.time() * 1000),
                            },
                            default=str,
                        )
                        + "\n"
                    )
            except Exception:
                pass
            # #endregion
        except Exception as exc:  # noqa: BLE001
            steps.append({"step": "stamp_hygiene", "ok": False, "error": str(exc)})

        if not named or not want:
            clear_phase(instance_id, root=root)
            return _timed(
                {
                    "ok": bool(live.get("tape_ok")),
                    "action": "hold" if live.get("tape_ok") else "skipped",
                    "reason": None if live.get("tape_ok") else "no_assignment",
                    "instance_id": instance_id,
                    "want": want or None,
                    "session_id": live.get("session_id"),
                    "steps": steps,
                }
            )

        probe = _probe_ui(instance_id, root=root)
        place = str(probe.get("place") or "")
        local_want = _is_local_flagship(want)
        proven = _proven_player_place(place, local=local_want)
        on = bool(
            live.get("tape_ok")
            and _on_want(instance_id, want, live.get("session_id"), root=root)
        )
        steps.append(
            {
                "step": "probe",
                "place": place,
                "player": proven,
                "on_want": on,
                "tape_ok": bool(live.get("tape_ok")),
                "needs_fs": _needs_fullscreen(place),
            }
        )

        # Stamp matches WANT: hold only when capture chrome is fullscreen
        # (or dump is silent — empty hierarchy is normal once FS).
        # Windowed / section_grid → punch FS (do not reopen the channel).
        if on:
            # Wire allow_freeze_restart: aged freeze must not stamp-hold forever.
            if allow_freeze_restart:
                try:
                    from .desk_freeze import run_desk_freeze_gate

                    freeze = run_desk_freeze_gate(
                        instance_id, root=root, allow_recover=False
                    )
                    steps.append(
                        {
                            "step": "freeze_gate",
                            "frozen_now": freeze.get("frozen_now"),
                            "needs_recover": freeze.get("needs_recover"),
                            "freeze_age_s": freeze.get("freeze_age_s"),
                            "stuck_reason": freeze.get("stuck_reason"),
                        }
                    )
                    if freeze.get("needs_recover"):
                        from .desk_orchestrator import restart_frozen_take

                        restarted = restart_frozen_take(
                            instance_id,
                            root=root,
                            minutes=minutes,
                            channel_id=want,
                            why=str(
                                freeze.get("stuck_reason") or "picture_frozen"
                            ),
                            want_record=want_record,
                        )
                        if str(restarted.get("reason") or "") == "freeze_keeps_tape":
                            steps.append(
                                {
                                    "step": "freeze_keeps_tape",
                                    "ok": True,
                                    "skipped": True,
                                    "reason": "freeze_keeps_tape",
                                }
                            )
                        else:
                            steps.append(
                                {
                                    "step": "freeze_restart",
                                    "ok": bool(restarted.get("ok")),
                                    "skipped": restarted.get("skipped"),
                                    "reason": restarted.get("reason")
                                    or restarted.get("why"),
                                }
                            )
                            clear_phase(instance_id, root=root)
                            return _timed(
                                {
                                    "ok": bool(restarted.get("ok")),
                                    "action": (
                                        "freeze_restarted"
                                        if restarted.get("ok")
                                        else "failed"
                                    ),
                                    "reason": (
                                        None
                                        if restarted.get("ok")
                                        else (
                                            restarted.get("reason")
                                            or restarted.get("why")
                                            or "freeze_restart_failed"
                                        )
                                    ),
                                    "instance_id": instance_id,
                                    "want": want,
                                    "session_id": (
                                        (
                                            _live_session(instance_id, root=root) or {}
                                        ).get("session_id")
                                    ),
                                    "place": place,
                                    "steps": steps,
                                    "restart": restarted,
                                }
                            )
                except Exception as exc:  # noqa: BLE001
                    steps.append(
                        {"step": "freeze_gate", "ok": False, "error": str(exc)}
                    )
            silent_ok = place in {"dump_dead", "unknown", ""}
            if proven or silent_ok:
                _clear_retune_cooldown(instance_id, root=root)
                clear_phase(instance_id, root=root)
                return _timed(
                    {
                        "ok": True,
                        "action": "hold",
                        "reason": (
                            "stamp_silent_player" if silent_ok and not proven else "stamp_fullscreen"
                        ),
                        "instance_id": instance_id,
                        "want": want,
                        "session_id": live.get("session_id"),
                        "place": place or "dump_dead",
                        "steps": steps,
                    }
                )
            fs = ensure_fullscreen(instance_id, want=want, root=root, probe=probe)
            fs_place = str(fs.get("place") or place)
            landed = bool(fs.get("ok")) and _proven_player_place(
                fs_place, local=local_want
            )
            steps.append(
                {
                    "step": "fullscreen",
                    **{
                        k: fs.get(k)
                        for k in ("ok", "action", "place", "error")
                        if fs.get(k) is not None
                    },
                    "why": "stamp_windowed_chrome",
                }
            )
            if landed:
                _clear_retune_cooldown(instance_id, root=root)
                clear_phase(instance_id, root=root)
                return _timed(
                    {
                        "ok": True,
                        "action": "hold",
                        "reason": "stamp_fullscreen_punched",
                        "instance_id": instance_id,
                        "want": want,
                        "session_id": live.get("session_id"),
                        "place": fs_place,
                        "steps": steps,
                    }
                )
            clear_phase(instance_id, root=root)
            return _timed(
                {
                    "ok": False,
                    "action": "failed",
                    "reason": "not_fullscreen",
                    "instance_id": instance_id,
                    "want": want,
                    "session_id": live.get("session_id"),
                    "place": fs_place,
                    "steps": steps,
                    "tape_kept": bool(live.get("tape_ok")),
                }
            )

        # Open → prove chrome → fullscreen → only then stamp / cutover tape.
        _clear_retune_cooldown(instance_id, root=root)
        out = _retune_want(
            instance_id,
            want,
            root=root,
            minutes=minutes,
            steps=steps,
            why="schedule_retune",
        )
        if out.get("skipped") or not out.get("ok"):
            # A missed channel does not stop a tape. If this seat is dark,
            # start capture on what is already playing.
            if want_record and not live.get("tape_ok"):
                try:
                    from .farm_loop import start_on_air_record

                    started = start_on_air_record(
                        instance_id=instance_id,
                        channel_id=want or "ON_AIR_CONTINUE",
                        minutes=minutes,
                        detach=True,
                        root=root,
                        skip_off_air_gate=True,
                    )
                    steps.append(
                        {
                            "step": "tape_start_keep_rolling",
                            "ok": bool(started.get("ok")),
                            "channel_id": want,
                            "error": started.get("error"),
                            "reason": "open_failed_still_record",
                        }
                    )
                    if started.get("ok"):
                        live = _live_session(instance_id, root=root)
                except Exception as exc:  # noqa: BLE001
                    steps.append(
                        {
                            "step": "tape_start_keep_rolling",
                            "ok": False,
                            "error": str(exc),
                        }
                    )
            clear_phase(instance_id, root=root)
            return _timed(
                {
                    "ok": False,
                    "action": "failed",
                    "reason": out.get("reason") or "open_failed",
                    "instance_id": instance_id,
                    "want": want,
                    "session_id": live.get("session_id"),
                    "place": place,
                    "steps": steps,
                    "restart": out,
                    "tape_kept": bool(live.get("tape_ok")),
                }
            )

        proof = _prove_want(
            instance_id,
            want,
            root=root,
            identity=_identity_from_opened(out.get("opened")),
        )
        steps.append(
            {
                "step": "prove",
                "ok": bool(proof.get("ok")),
                "why": proof.get("why"),
                "blob": proof.get("blob"),
            }
        )
        if not proof.get("ok"):
            # One retry open, then fail loud — never stamp unproven chrome.
            out = _retune_want(
                instance_id,
                want,
                root=root,
                minutes=minutes,
                steps=steps,
                why="schedule_retune_retry",
            )
            proof = _prove_want(
                instance_id,
                want,
                root=root,
                identity=_identity_from_opened(out.get("opened")),
            )
            steps.append(
                {
                    "step": "prove_retry",
                    "ok": bool(proof.get("ok")),
                    "why": proof.get("why"),
                    "blob": proof.get("blob"),
                    "open_ok": bool(out.get("ok")),
                }
            )
            if not proof.get("ok"):
                clear_phase(instance_id, root=root)
                return _timed(
                    {
                        "ok": False,
                        "action": "failed",
                        "reason": "identity_unproven",
                        "instance_id": instance_id,
                        "want": want,
                        "place": place,
                        "steps": steps,
                        "restart": out,
                        "match": proof,
                        "tape_kept": bool(live.get("tape_ok")),
                    }
                )

        fs = ensure_fullscreen(instance_id, want=want, root=root)
        fs_place = str(fs.get("place") or "")
        # After a successful prove, empty dump / player_or_blank means the
        # player is up — do not require ensure_fullscreen ok=True (double-tap
        # on an already-fullscreen surface often returns ok=False dump_dead and
        # used to block tape start after ESPN/CNN opens).
        landed = fs_place in {
            "dump_dead",
            "unknown",
            "player_or_blank",
            "player",
        } or (
            bool(fs.get("ok")) and _proven_player_place(fs_place, local=local_want)
        )
        steps.append(
            {
                "step": "fullscreen",
                **{k: fs.get(k) for k in ("ok", "action", "place", "error")},
            }
        )
        if not landed:
            clear_phase(instance_id, root=root)
            return _timed(
                {
                    "ok": False,
                    "action": "failed",
                    "reason": "not_fullscreen",
                    "instance_id": instance_id,
                    "want": want,
                    "place": fs_place or place,
                    "steps": steps,
                    "restart": out,
                }
            )

        live = _live_session(instance_id, root=root)
        proved_identity = proof.get("identity") if isinstance(proof.get("identity"), dict) else {}
        if want_record:
            if live.get("tape_ok") and _on_want(
                instance_id, want, live.get("session_id"), root=root
            ):
                _stamp_cutover(
                    instance_id,
                    want,
                    root=root,
                    steps=steps,
                    identity=proved_identity,
                )
            elif live.get("tape_ok"):
                # Prior tape was a different channel. Cut over only after prove.
                cut = _cutover_named_tape(
                    instance_id,
                    want,
                    root=root,
                    steps=steps,
                    identity=proved_identity,
                )
                if not cut.get("ok"):
                    clear_phase(instance_id, root=root)
                    return _timed(
                        {
                            "ok": False,
                            "action": "failed",
                            "reason": cut.get("error") or "cutover_failed",
                            "instance_id": instance_id,
                            "want": want,
                            "place": fs_place,
                            "steps": steps,
                            "restart": out,
                        }
                    )
                time.sleep(2.0)
                live = _live_session(instance_id, root=root)
            else:
                from .farm_loop import start_on_air_record

                started = start_on_air_record(
                    instance_id=instance_id,
                    channel_id=want,
                    minutes=minutes,
                    detach=True,
                    root=root,
                    skip_off_air_gate=True,
                )
                steps.append(
                    {
                        "step": "tape_start",
                        "ok": bool(started.get("ok")),
                        "channel_id": want,
                        "error": started.get("error"),
                    }
                )
                if not started.get("ok"):
                    clear_phase(instance_id, root=root)
                    return _timed(
                        {
                            "ok": False,
                            "action": "failed",
                            "reason": started.get("error") or "tape_start_failed",
                            "instance_id": instance_id,
                            "want": want,
                            "place": fs_place,
                            "steps": steps,
                            "restart": out,
                        }
                    )
                time.sleep(2.0)
                live = _live_session(instance_id, root=root)
                _stamp_cutover(
                    instance_id,
                    want,
                    root=root,
                    steps=steps,
                    identity=proved_identity,
                )
                # Detached start can lag the lock probe by a beat — re-read so
                # we do not report tape_start_failed while the take is live.
                if not live.get("tape_ok"):
                    time.sleep(1.5)
                    live = _live_session(instance_id, root=root)

        if live.get("tape_ok"):
            _clear_retune_cooldown(instance_id, root=root)
            clear_phase(instance_id, root=root)
            return _timed(
                {
                    "ok": True,
                    "action": "retuned",
                    "instance_id": instance_id,
                    "want": want,
                    "place": fs_place,
                    "session_id": live.get("session_id"),
                    "steps": steps,
                    "restart": out,
                }
            )
        clear_phase(instance_id, root=root)
        return _timed(
            {
                "ok": False,
                "action": "failed",
                "reason": "tape_start_failed",
                "instance_id": instance_id,
                "want": want,
                "place": fs_place,
                "steps": steps,
                "restart": out,
            }
        )
    finally:
        clear_phase(instance_id, root=root)


def reconcile_fleet(
    *,
    root: Path | None = None,
    minutes: float = 20.0,
    want_record: bool = True,
    max_seats: int | None = None,
) -> dict[str, Any]:
    """Reconcile every enabled seat (supervisor entry for desk/watchdog)."""
    root = ensure_data_layout(root)
    try:
        from .desk_orchestrator import enabled_streamers, _desk_max_streams

        rows = list(enabled_streamers(root))
        cap = int(max_seats if max_seats is not None else _desk_max_streams())
    except Exception:
        rows = []
        cap = 2
    results = []
    for row in rows[:cap]:
        iid = str(row.get("id") or "")
        if not iid:
            continue
        try:
            results.append(
                reconcile_seat(
                    iid,
                    root=root,
                    minutes=minutes,
                    want_record=want_record,
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                {
                    "ok": False,
                    "action": "failed",
                    "instance_id": iid,
                    "error": str(exc),
                }
            )
    return {
        "ok": all(r.get("ok") for r in results) if results else True,
        "utc": _now_iso(),
        "results": results,
        "n": len(results),
    }
