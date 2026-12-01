"""Upload verdict stretches to the farm bucket and pull shared marks back.

The hosted page reads verdict/queue.json. Each person's keep, mute, or drop
is stored in Firestore ``verdict_marks``, so several people can label without
a tunnel to this PC.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .coverage_farm import farm_label_dir, streamers_capture_root
from .farm_cloud_sync import BUCKET
from .fleet_cloud import _gcloud_bin

QUEUE_OBJECT = "verdict/queue.json"
MARKS = ("keep", "mute", "drop")
_MAX_AUDIO_S = 30.0
_MAX_FRAMES = 6


def _upload_error(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if "ERROR" in line or "error" in line.lower() or "Reauthentication" in line]
    return "\n".join(lines[-6:]) or text.strip()[-400:]


def _upload_once(local: Path, object_name: str) -> None:
    env = os.environ.copy()
    env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
    env.pop("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", None)
    out_fd, out_name = tempfile.mkstemp(prefix="verdict_gcloud_", suffix=".log")
    err_fd, err_name = tempfile.mkstemp(prefix="verdict_gcloud_", suffix=".log")
    os.close(out_fd)
    os.close(err_fd)
    out_path, err_path = Path(out_name), Path(err_name)
    try:
        with out_path.open("w", encoding="utf-8", errors="replace") as out, err_path.open(
            "w", encoding="utf-8", errors="replace"
        ) as err:
            proc = subprocess.run(
                [_gcloud_bin(), "storage", "cp", "--quiet", str(local), f"gs://{BUCKET}/{object_name}"],
                env=env,
                stdout=out,
                stderr=err,
                timeout=180,
                check=False,
            )
        if proc.returncode == 0:
            return
        err = _upload_error(
            err_path.read_text(encoding="utf-8", errors="replace")
            + out_path.read_text(encoding="utf-8", errors="replace")
        )
    finally:
        out_path.unlink(missing_ok=True)
        err_path.unlink(missing_ok=True)
    if "Reauthentication" in err or "auth login" in err:
        raise RuntimeError("gcloud needs a fresh login. Run: gcloud auth login")
    raise RuntimeError(err or "upload failed")


def _upload(local: Path, object_name: str) -> None:
    """Copy one file into the crowd bucket. A dropped connection is tried again."""
    last = "upload failed"
    for attempt in range(3):
        try:
            _upload_once(local, object_name)
            return
        except RuntimeError as exc:
            last = str(exc)
            if "auth login" in last:
                raise
            if attempt == 2:
                raise
    raise RuntimeError(last)


def _upload_many(pairs: list[tuple[Path, str]], *, workers: int = 8) -> None:
    from concurrent.futures import ThreadPoolExecutor

    if not pairs:
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda item: _upload(item[0], item[1]), pairs))


def _upload_tree(work: Path) -> None:
    """Upload one staged site folder, one file at a time."""
    stills = work / "stills"
    if stills.is_dir():
        for path in sorted(stills.rglob("*")):
            if path.is_file():
                rel = path.relative_to(work).as_posix()
                _upload(path, f"verdict/{rel}")
    audio = work / "audio"
    if audio.is_dir():
        for path in sorted(audio.glob("*.wav")):
            _upload(path, f"verdict/audio/{path.name}")
    for name in ("triage.json", "desk.json", "schedule.json"):
        path = work / name
        if path.is_file():
            _upload(path, f"verdict/{name}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def episode_id(session: str, t0: float, t1: float) -> str:
    return f"{session}|{float(t0):.3f}|{float(t1):.3f}"


def safe_id(episode: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", episode).strip("_")[:180]


def _load_triage(root: Path | None = None) -> dict[str, Any]:
    path = farm_label_dir(root) / "audit" / "EPISODE_TRIAGE.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _load_done(root: Path | None = None) -> dict[str, Any]:
    path = farm_label_dir(root) / "audit" / "EPISODE_HUMAN_FRAMES.json"
    if not path.is_file():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")).get("done") or {})
    except (OSError, json.JSONDecodeError):
        return {}


def pending_episodes(
    triage: dict[str, Any],
    done: dict[str, Any] | None = None,
    *,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Disagree stretches that still need a person. Already-done keys are skipped."""
    done = done or {}
    out: list[dict[str, Any]] = []
    for session_row in triage.get("sessions") or []:
        session = str(session_row.get("session") or "")
        if not session or "/" in session or "\\" in session:
            continue
        for episode in session_row.get("episodes") or []:
            action = str((episode.get("action") or {}).get("do") or "")
            if action != "human_review":
                continue
            try:
                t0 = float(episode["t0"])
                t1 = float(episode["t1"])
            except (KeyError, TypeError, ValueError):
                continue
            if t1 < t0:
                t0, t1 = t1, t0
            eid = episode_id(session, t0, t1)
            if eid in done:
                continue
            story = episode.get("story") or []
            visual = ""
            if story and isinstance(story[0], dict):
                visual = str(story[0].get("visual") or "")
            out.append(
                {
                    "id": eid,
                    "session": session,
                    "t0": t0,
                    "t1": t1,
                    "len_s": round(t1 - t0, 3),
                    "channel": str(session_row.get("channel") or session_row.get("channel_id") or ""),
                    "why": str(episode.get("why") or (episode.get("action") or {}).get("why") or ""),
                    "caption": visual[:400],
                }
            )
            if len(out) >= int(limit):
                return out
    return out


def _slice_wav(src: Path, dest: Path, t0: float, t1: float) -> float:
    end = min(float(t1), float(t0) + _MAX_AUDIO_S)
    with wave.open(str(src), "rb") as wf:
        rate = wf.getframerate() or 1
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        nframes = wf.getnframes()
        dur = nframes / float(rate)
        start_s = max(0.0, float(t0))
        end_s = min(dur, end)
        if end_s <= start_s:
            end_s = min(dur, start_s + 1.0)
        wf.setpos(min(int(start_s * rate), max(0, nframes - 1)))
        frames = wf.readframes(max(1, int((end_s - start_s) * rate)))
    with wave.open(str(dest), "wb") as out:
        out.setnchannels(nch)
        out.setsampwidth(sw)
        out.setframerate(rate)
        out.writeframes(frames)
    return round(end_s - start_s, 3)


def _frame_times(t0: float, t1: float) -> list[float]:
    span = max(0.0, float(t1) - float(t0))
    if span <= 0:
        return [round(float(t0), 1)]
    step = max(1.0, span / _MAX_FRAMES)
    times: list[float] = []
    t = float(t0)
    while t <= float(t1) + 1e-6 and len(times) < _MAX_FRAMES:
        times.append(round(t, 1))
        t += step
    return times or [round(float(t0), 1)]


def _still_file(stills: Path, t: float) -> Path | None:
    for candidate in (round(float(t), 1), float(int(round(float(t))))):
        path = stills / f"still_t{candidate:07.1f}.jpg"
        if path.is_file():
            return path
    return None


def _existing_stills(session_dir: Path, times: list[float]) -> list[tuple[float, Path]]:
    stills = session_dir / "stills"
    found: list[tuple[float, Path]] = []
    seen: set[str] = set()
    if not stills.is_dir():
        return found
    for t in times:
        path = _still_file(stills, t)
        if path is None or path.name in seen:
            continue
        seen.add(path.name)
        found.append((t, path))
    return found


def publish(*, limit: int = 24, root: Path | None = None) -> dict[str, Any]:
    """Upload a batch of disagree stretches and replace verdict/queue.json."""
    triage = _load_triage(root)
    rows = pending_episodes(triage, _load_done(root), limit=limit)
    work = farm_label_dir(root) / "audit" / "verdict_cloud"
    work.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for row in rows:
        session_dir = streamers_capture_root(root) / row["session"]
        wav = session_dir / "audio.wav"
        if not wav.is_file():
            skipped.append({"id": row["id"], "why": "no audio.wav"})
            continue
        sid = safe_id(row["id"])
        local_wav = work / f"{sid}.wav"
        try:
            heard = _slice_wav(wav, local_wav, row["t0"], row["t1"])
        except (wave.Error, OSError) as exc:
            skipped.append({"id": row["id"], "why": str(exc)[:160]})
            continue
        audio_object = f"verdict/clips/{sid}.wav"
        _upload(local_wav, audio_object)
        frames: list[dict[str, Any]] = []
        for i, (t_s, path) in enumerate(_existing_stills(session_dir, _frame_times(row["t0"], row["t1"]))):
            object_name = f"verdict/clips/{sid}/still_{i}.jpg"
            _upload(path, object_name)
            frames.append({"t_s": round(float(t_s) - float(row["t0"]), 2), "object": object_name})
        items.append(
            {
                "id": row["id"],
                "session": row["session"],
                "t0": row["t0"],
                "t1": row["t1"],
                "channel": row["channel"],
                "why": row["why"],
                "caption": row["caption"],
                "duration_s": heard,
                "audio_object": audio_object,
                "frames": frames,
            }
        )
    payload = {"items": items, "updated_utc": _now(), "skipped": len(skipped)}
    local = work / "queue.json"
    local.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _upload(local, QUEUE_OBJECT)
    return {"ok": True, "uploaded": len(items), "skipped": skipped, "object": f"gs://{BUCKET}/{QUEUE_OBJECT}"}


def schedule_view(board: dict[str, Any]) -> dict[str, Any]:
    """Read-only rows for the public schedule grid."""
    rows = []
    now = None
    for row in board.get("timeline") or []:
        if not isinstance(row, dict):
            continue
        item = {
            "day": str(row.get("day_short") or ""),
            "time": str(row.get("time_range") or ""),
            "player_1": str(row.get("label_a") or row.get("stream_a") or ""),
            "player_2": str(row.get("label_b") or row.get("stream_b") or ""),
            "why": str(row.get("why") or ""),
            "length": str(row.get("duration_label") or ""),
            "now": bool(row.get("is_now")),
        }
        rows.append(item)
        if item["now"]:
            now = item
    return {
        "updated_utc": str(board.get("built_utc") or board.get("local_et") or ""),
        "now": now,
        "rows": rows,
    }


def _stage_chunk(triage: dict[str, Any], work: Path, capture: Path) -> tuple[list[str], list[tuple[Path, str]], int]:
    from .farm_episode_viewer import _slice_wav

    ready: list[str] = []
    pairs: list[tuple[Path, str]] = []
    stills_n = 0
    for session_row in triage.get("sessions") or []:
        session_row.pop("session_dir", None)
        session = str(session_row.get("session") or "")
        for episode in session_row.get("episodes") or []:
            if not episode.get("in_chunk"):
                continue
            try:
                t0 = float(episode["t0"])
                t1 = float(episode["t1"])
            except (KeyError, TypeError, ValueError):
                continue
            eid = episode_id(session, t0, t1)
            try:
                wav = _slice_wav(session, t0, t1, pad_s=0.0)
            except (FileNotFoundError, wave.Error, OSError):
                episode["in_chunk"] = False
                episode["frames"] = []
                continue
            audio = work / "audio" / f"{safe_id(eid)}.wav"
            audio.parent.mkdir(parents=True, exist_ok=True)
            audio.write_bytes(wav)
            pairs.append((audio, f"verdict/audio/{audio.name}"))
            for frame in episode.get("frames") or []:
                name = str(frame.get("still_name") or "")
                if not name or "/" in name or "\\" in name or ".." in name:
                    continue
                src = capture / session / "stills" / name
                if not src.is_file():
                    frame["still_url"] = None
                    continue
                dest = work / "stills" / session / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.is_file():
                    shutil.copyfile(src, dest)
                pairs.append((dest, f"verdict/stills/{session}/{name}"))
                stills_n += 1
            ready.append(eid)
    return ready, pairs, stills_n


def publish_site(*, chunk_size: int = 0, root: Path | None = None) -> dict[str, Any]:
    """Upload the verdict desk in 16-stretch pages, plus the desk and the schedule."""
    from .farm_episode_viewer import _enrich, _load_triage, _overnight_dashboard
    from .recording_schedule import schedule_path

    source = _load_triage()
    probe = _enrich(source, chunk_size=1, cap=1, skip=0)
    pending_total = int((probe.get("chunk") or {}).get("pending_total") or 0)
    limit = pending_total if int(chunk_size) <= 0 else min(int(chunk_size), pending_total)
    work = farm_label_dir(root) / "audit" / "verdict_site"
    work.mkdir(parents=True, exist_ok=True)
    capture = streamers_capture_root(root)
    try:
        desk = _overnight_dashboard()
    except Exception as exc:  # noqa: BLE001
        desk = {"ok": False, "error": str(exc)}
    (work / "desk.json").write_text(json.dumps(desk, default=str), encoding="utf-8")
    board_path = schedule_path(root)
    board = json.loads(board_path.read_text(encoding="utf-8")) if board_path.is_file() else {}
    (work / "schedule.json").write_text(json.dumps(schedule_view(board)), encoding="utf-8")
    _upload(work / "desk.json", "verdict/desk.json")
    _upload(work / "schedule.json", "verdict/schedule.json")
    index: dict[str, Any] = {"pending_total": pending_total, "chunks": []}
    uploaded = 0
    stills_n = 0
    step = 16
    skip = 0
    while skip < limit:
        triage = _enrich(source, chunk_size=step, cap=step, skip=skip)
        ready, pairs, still_count = _stage_chunk(triage, work, capture)
        if not ready:
            break
        triage.setdefault("chunk", {})["ready"] = ready
        triage["chunk"]["pending_total"] = pending_total
        name = f"chunks/{skip // step:04d}.json"
        local = work / name
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(json.dumps(triage), encoding="utf-8")
        pairs.append((local, f"verdict/{name}"))
        _upload_many(pairs)
        if skip == 0:
            _upload(local, "verdict/triage.json")
        index["chunks"].append({"object": f"verdict/{name}", "ids": ready})
        index_path = work / "index.json"
        index_path.write_text(json.dumps(index), encoding="utf-8")
        _upload(index_path, "verdict/index.json")
        uploaded += len(ready)
        stills_n += still_count
        print(
            json.dumps({"chunk": skip // step, "ready": len(ready), "uploaded": uploaded, "pending": pending_total}),
            flush=True,
        )
        skip += step
    return {"ok": True, "ready": uploaded, "pending": pending_total, "stills": stills_n, "chunks": len(index["chunks"])}


def _gcloud(args: list[str]) -> None:
    env = os.environ.copy()
    env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
    env.pop("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", None)
    out_fd, out_name = tempfile.mkstemp(prefix="verdict_gcloud_", suffix=".log")
    err_fd, err_name = tempfile.mkstemp(prefix="verdict_gcloud_", suffix=".log")
    os.close(out_fd)
    os.close(err_fd)
    out_path, err_path = Path(out_name), Path(err_name)
    try:
        with out_path.open("w", encoding="utf-8", errors="replace") as out, err_path.open(
            "w", encoding="utf-8", errors="replace"
        ) as err:
            proc = subprocess.run(
                [_gcloud_bin(), *args, "--quiet"],
                env=env,
                stdout=out,
                stderr=err,
                timeout=600,
                check=False,
            )
        if proc.returncode == 0:
            return
        err = (err_path.read_text(encoding="utf-8", errors="replace") or out_path.read_text(encoding="utf-8", errors="replace")).strip()
    finally:
        out_path.unlink(missing_ok=True)
        err_path.unlink(missing_ok=True)
    if "Reauthentication" in err or "auth login" in err:
        raise RuntimeError("gcloud needs a fresh login. Run: gcloud auth login")
    raise RuntimeError(err[-500:] or "upload failed")


def pull(*, root: Path | None = None) -> dict[str, Any]:
    """Copy shared Firestore marks into the local verdict file."""
    from .farm_episode_viewer import _save_human_frames
    from .fleet_cloud import firestore_client

    db = firestore_client(root)
    applied = 0
    for doc in db.collection("verdict_marks").stream():
        row = doc.to_dict() or {}
        mark = str(row.get("mark") or "")
        session = str(row.get("session") or "")
        if mark not in MARKS or not session:
            continue
        try:
            t0 = float(row.get("t0"))
            t1 = float(row.get("t1"))
        except (TypeError, ValueError):
            continue
        _save_human_frames(
            session,
            marks={str(t0): mark},
            t0=t0,
            t1=t1,
            done=True,
            by=str(row.get("by") or ""),
            mark=mark,
        )
        applied += 1
    return {"ok": True, "applied": applied}


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Publish verdict clips or pull shared marks")
    sub = p.add_subparsers(dest="cmd", required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("--limit", type=int, default=24)
    site = sub.add_parser("publish-site")
    site.add_argument("--chunk", type=int, default=0, help="How many stretches to publish. 0 means the whole queue.")
    sub.add_parser("pull")
    args = p.parse_args(argv)
    if args.cmd == "publish":
        print(json.dumps(publish(limit=int(args.limit)), indent=2), flush=True)
    elif args.cmd == "publish-site":
        print(json.dumps(publish_site(chunk_size=int(args.chunk)), indent=2), flush=True)
    else:
        print(json.dumps(pull(), indent=2), flush=True)
    return 0
