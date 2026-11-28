"""Ship sealed capture chunks to GCS as they land — don't wait for take end.

On each ``chunk_ok`` WAV, background-copy to:
  gs://{BUCKET}/windows_lab/authorized_sources/{session_id}/{audio_NNNN.wav}

Local files are never deleted. Cloud sha256 metadata is the verify mark.
Desk tick also sweeps live locks so already-running takes catch up.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BUCKET = (
    os.environ.get("OHUSH_CHUNK_BUCKET")
    or os.environ.get("OHUSH_RESEARCH_BUCKET")
    or "hushdev-748439071367-research"
)
PROJECT = os.environ.get("OHUSH_GCP_PROJECT") or "hushdev"
PREFIX = "windows_lab/authorized_sources"
MANIFEST_NAME = "chunk_ship.jsonl"
STATE_NAME = "chunk_ship_state.json"
GCLOUD_CANDIDATES = (
    Path(os.environ.get("OHUSH_GCLOUD") or ""),
    Path(r"C:\Users\faceo\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
    Path(r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
    Path(r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
)

_ship_lock = threading.Lock()
_inflight: set[str] = set()
_MIN_WAV_BYTES = 64 * 1024
_DISK_PAGE_FREE_GB = 40.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gcloud() -> Path:
    for p in GCLOUD_CANDIDATES:
        if p and p.is_file():
            return p
    which = __import__("shutil").which("gcloud") or __import__("shutil").which("gcloud.cmd")
    if which:
        return Path(which)
    raise FileNotFoundError("gcloud not found — install Google Cloud SDK")


def object_uri(session_id: str, name: str) -> str:
    return f"gs://{BUCKET}/{PREFIX}/{session_id}/{name}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sa_env() -> dict[str, str]:
    """Prefer a service-account key so overnight ship does not need interactive login."""
    env = dict(os.environ)
    for key in ("OHUSH_GCP_SA_JSON", "GOOGLE_APPLICATION_CREDENTIALS"):
        raw = (env.get(key) or "").strip()
        if raw and Path(raw).is_file():
            env["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"] = raw
            env["GOOGLE_APPLICATION_CREDENTIALS"] = raw
            return env
    for cand in (
        Path(r"C:\OHushData\farm\gcp_sa.json"),
        Path(r"C:\OHushData\farm\service_account.json"),
    ):
        if cand.is_file():
            env["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"] = str(cand)
            env["GOOGLE_APPLICATION_CREDENTIALS"] = str(cand)
            env.setdefault("OHUSH_GCP_SA_JSON", str(cand))
            return env
    return env


def _run_gcloud(args: list[str], *, timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
    exe = _gcloud()
    return subprocess.run(
        [str(exe), *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=os.name == "nt" and str(exe).lower().endswith(".cmd"),
        env=_sa_env(),
    )


def already_verified(dest: str, digest: str, size: int) -> bool:
    try:
        described = _run_gcloud(
            [
                "storage",
                "objects",
                "describe",
                dest,
                "--format=json",
                f"--project={PROJECT}",
            ],
            timeout=120.0,
        )
    except Exception:
        return False
    if described.returncode != 0 or not (described.stdout or "").strip():
        return False
    try:
        body = json.loads(described.stdout)
    except Exception:
        return False
    meta = body.get("custom_fields") or body.get("metadata") or {}
    return str(meta.get("sha256") or "") == digest and int(body.get("size") or 0) == size


def _load_state(session_dir: Path) -> dict[str, Any]:
    path = session_dir / STATE_NAME
    if not path.is_file():
        return {"shipped": {}, "failures": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"shipped": {}, "failures": {}}


def _save_state(session_dir: Path, state: dict[str, Any]) -> None:
    state["updated_utc"] = _now()
    (session_dir / STATE_NAME).write_text(
        json.dumps(state, indent=2) + "\n", encoding="utf-8"
    )


def _append_manifest(session_dir: Path, row: dict[str, Any]) -> None:
    path = session_dir / MANIFEST_NAME
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def _emit(event: str, **kwargs: Any) -> None:
    try:
        from .farm_ops import emit

        emit(event, **kwargs)
    except Exception:
        pass


def _notify(event: str, *, detail: str, dedupe_key: str, root: Path | None = None) -> None:
    try:
        from .notify import notify

        notify(event, detail=detail, dedupe_key=dedupe_key, root=root)
    except Exception:
        pass


def ship_wav(
    session_dir: Path | str,
    wav_name: str,
    *,
    background: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Upload one sealed WAV. Background by default so capture is not blocked."""
    session_dir = Path(session_dir)
    wav_name = Path(wav_name).name
    if not wav_name.lower().endswith(".wav"):
        return {"ok": False, "error": "not_wav", "wav": wav_name}
    key = f"{session_dir.resolve()}::{wav_name}"
    if background:
        with _ship_lock:
            if key in _inflight:
                return {"ok": True, "skipped": True, "reason": "inflight", "wav": wav_name}
            _inflight.add(key)

        def _run() -> None:
            try:
                ship_wav(session_dir, wav_name, background=False, force=force)
            finally:
                with _ship_lock:
                    _inflight.discard(key)

        threading.Thread(target=_run, name=f"chunk-ship-{wav_name}", daemon=True).start()
        return {"ok": True, "queued": True, "wav": wav_name}

    path = session_dir / wav_name
    session_id = session_dir.name
    if not path.is_file():
        return {"ok": False, "error": "missing", "wav": wav_name}
    size = path.stat().st_size
    if size < _MIN_WAV_BYTES:
        return {"ok": False, "error": "too_small", "wav": wav_name, "bytes": size}

    state = _load_state(session_dir)
    shipped = state.setdefault("shipped", {})
    prior = shipped.get(wav_name) or {}
    if not force and prior.get("cloud_verified") and prior.get("bytes") == size:
        return {"ok": True, "skipped": True, "reason": "already_shipped", "wav": wav_name}

    digest = sha256_file(path)
    dest = object_uri(session_id, wav_name)
    if not force and already_verified(dest, digest, size):
        row = {
            "utc": _now(),
            "wav": wav_name,
            "bytes": size,
            "sha256": digest,
            "object": dest,
            "cloud_verified": True,
            "skipped": True,
        }
        shipped[wav_name] = row
        _save_state(session_dir, state)
        _append_manifest(session_dir, row)
        return {"ok": True, "skipped": True, "reason": "cloud_verified", **row}

    try:
        cp = _run_gcloud(
            [
                "storage",
                "cp",
                str(path),
                dest,
                f"--custom-metadata=sha256={digest}",
                f"--project={PROJECT}",
                "--quiet",
            ],
            timeout=900.0,
        )
    except Exception as exc:  # noqa: BLE001
        return _fail(session_dir, wav_name, dest, digest, size, str(exc)[:400], state)

    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or f"gcloud_rc={cp.returncode}").strip()[:400]
        return _fail(session_dir, wav_name, dest, digest, size, err, state)

    verified = already_verified(dest, digest, size)
    row = {
        "utc": _now(),
        "wav": wav_name,
        "bytes": size,
        "sha256": digest,
        "object": dest,
        "cloud_verified": verified,
    }
    shipped[wav_name] = row
    state.setdefault("failures", {}).pop(wav_name, None)
    _save_state(session_dir, state)
    _append_manifest(session_dir, row)
    _emit(
        "chunk_ship_ok" if verified else "chunk_ship_unverified",
        detail=f"{wav_name} -> {dest}",
        session_id=session_id,
        ok=verified,
        extra=row,
    )
    return {"ok": verified, **row}


def _fail(
    session_dir: Path,
    wav_name: str,
    dest: str,
    digest: str,
    size: int,
    err: str,
    state: dict[str, Any],
) -> dict[str, Any]:
    fails = state.setdefault("failures", {})
    n = int((fails.get(wav_name) or {}).get("n") or 0) + 1
    fails[wav_name] = {"n": n, "utc": _now(), "error": err}
    _save_state(session_dir, state)
    row = {
        "utc": _now(),
        "wav": wav_name,
        "bytes": size,
        "sha256": digest,
        "object": dest,
        "cloud_verified": False,
        "error": err,
        "fail_n": n,
    }
    _append_manifest(session_dir, row)
    _emit(
        "chunk_ship_fail",
        detail=f"{wav_name}: {err}",
        session_id=session_dir.name,
        ok=False,
        extra=row,
    )
    # Page after repeated failures (auth / bucket / disk).
    if n >= 2:
        root = session_dir.parent.parent if session_dir.parent.name == "authorized_sources" else None
        _notify(
            "upload_failed",
            detail=f"chunk_ship {session_dir.name}/{wav_name}: {err}",
            dedupe_key=f"chunk_ship:{session_dir.name}:{wav_name}",
            root=root,
        )
    return {"ok": False, **row}


def pending_wavs(session_dir: Path | str) -> list[str]:
    """Sealed WAVs not yet cloud-verified (skip the still-open last chunk if tiny)."""
    session_dir = Path(session_dir)
    state = _load_state(session_dir)
    shipped = state.get("shipped") or {}
    out: list[str] = []
    for path in sorted(session_dir.glob("audio_*.wav")):
        if path.stat().st_size < _MIN_WAV_BYTES:
            continue
        row = shipped.get(path.name) or {}
        if row.get("cloud_verified") and row.get("bytes") == path.stat().st_size:
            continue
        out.append(path.name)
    return out


def ship_pending(
    session_dir: Path | str,
    *,
    background: bool = True,
    limit: int = 32,
) -> dict[str, Any]:
    session_dir = Path(session_dir)
    names = pending_wavs(session_dir)[: int(limit)]
    rows = [ship_wav(session_dir, n, background=background) for n in names]
    return {
        "ok": True,
        "session_id": session_dir.name,
        "queued": names,
        "results": rows,
    }


def check_disk_pressure(*, root: Path | None = None, min_free_gb: float = _DISK_PAGE_FREE_GB) -> dict[str, Any]:
    """Page when capture volume is running out of space mid-take."""
    from .config import ensure_data_layout

    root = ensure_data_layout(root)
    try:
        import shutil

        usage = shutil.disk_usage(str(root))
        free_gb = round(usage.free / (1024**3), 2)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    out = {"ok": free_gb >= float(min_free_gb), "free_gb": free_gb, "min_free_gb": min_free_gb}
    if not out["ok"]:
        detail = f"disk free {free_gb} GB < {min_free_gb} GB under {root}"
        out["detail"] = detail
        _notify(
            "disk_pressure",
            detail=detail,
            dedupe_key="disk_pressure",
            root=root,
        )
        _emit("disk_pressure", detail=detail, ok=False, root=root)
    return out


def ship_live_locks(*, root: Path | None = None, background: bool = True) -> dict[str, Any]:
    """Desk tick: ship pending WAVs for every live streamers lock + disk check."""
    from .config import ensure_data_layout
    from .instances import list_instances
    from .locks import get_lock

    root = ensure_data_layout(root)
    disk = check_disk_pressure(root=root)
    sessions: list[dict[str, Any]] = []
    for row in list_instances(root):
        if row.get("source_kind", "streamers") != "streamers":
            continue
        iid = str(row.get("id") or "")
        lock = get_lock("streamers", iid, root=root)
        if not lock:
            continue
        sid = str(lock.get("session_id") or "")
        if not sid or sid.startswith("starting_"):
            continue
        sdir = root / "authorized_sources" / sid
        if not sdir.is_dir():
            continue
        pending = pending_wavs(sdir)
        ship = ship_pending(sdir, background=background) if pending else {"queued": []}
        sessions.append(
            {
                "instance_id": iid,
                "session_id": sid,
                "pending": pending,
                "ship": ship,
            }
        )
    out = {
        "ok": True,
        "checked_utc": _now(),
        "disk": disk,
        "sessions": sessions,
        "pending_total": sum(len(s.get("pending") or []) for s in sessions),
    }
    path = root / "indexes" / "CHUNK_SHIP.json"
    try:
        path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    except Exception:
        pass
    return out


def schedule_chunk_ship(out_dir: Path | str, wav_name: str) -> dict[str, Any]:
    """Hook from process_loopback ``chunk_ok`` — never raise into capture."""
    try:
        return ship_wav(out_dir, wav_name, background=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300], "wav": wav_name}
