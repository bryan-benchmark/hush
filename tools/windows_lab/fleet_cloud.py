"""Firestore + GCS helpers for the Hush fleet control plane.

Uses ``gcloud auth print-access-token`` (same account as Lab 1 GCS), so no
extra Application Default Credentials browser login is required.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .fleet_node import load_node
from .fleet_snapshot import snapshot_health

FIRESTORE_PROJECT_DEFAULT = "hushdev"
MACHINES = "fleet_machines"
HEARTBEATS = "fleet_heartbeats"
EVENTS = "fleet_events"
COMMANDS = "fleet_commands"
ALERTS = "fleet_alerts"
SCHEDULE = "fleet_schedule"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def project_id(root: Path | None = None) -> str:
    return str(load_node(root).get("firebase_project") or FIRESTORE_PROJECT_DEFAULT)


def _gcloud_bin() -> str:
    import os
    import shutil

    env = os.environ.get("CLOUDSDK_GCLOUD_BIN") or os.environ.get("OHUSH_GCLOUD")
    if env and Path(env).is_file():
        return env
    found = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if found:
        return found
    candidates = [
        Path.home() / "AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd",
        Path(r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
        Path(r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return "gcloud"


def _access_token() -> str:
    proc = subprocess.run(
        [_gcloud_bin(), "auth", "print-access-token"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        shell=False,
    )
    tok = (proc.stdout or "").strip()
    if proc.returncode != 0 or not tok:
        err = (proc.stderr or proc.stdout or "gcloud_token_failed").strip()
        raise RuntimeError(err)
    return tok


def firestore_client(root: Path | None = None):
    from google.cloud import firestore
    from google.oauth2.credentials import Credentials

    creds = Credentials(_access_token())
    return firestore.Client(project=project_id(root), credentials=creds)


def publish_heartbeat(snap: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Upsert machine registry + heartbeat doc from a node snapshot."""
    mid = str(snap.get("machine_id") or "").strip()
    if not mid:
        return {"ok": False, "error": "missing_machine_id"}
    health = snapshot_health(snap)
    try:
        db = firestore_client(root)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"firestore_client:{exc}"}

    machine_doc = {
        "machine_id": mid,
        "display_name": snap.get("display_name"),
        "roles": snap.get("roles") or [],
        "max_streams": snap.get("max_streams"),
        "last_seen_utc": snap.get("utc") or _now(),
        "health": health,
        "updated_utc": _now(),
    }
    hb_doc = {
        "machine_id": mid,
        "utc": snap.get("utc") or _now(),
        "health": health,
        "roles": snap.get("roles") or [],
        "daypart": snap.get("daypart") or {},
        "node_mode": snap.get("node_mode") or {},
        "streams": snap.get("streams") or [],
        "schedule": snap.get("schedule") or {},
        "stream_status": snap.get("stream_status") or {},
        "booth": snap.get("booth") or {},
        "tasks": snap.get("tasks") or {},
        "memory": snap.get("memory") or {},
        "host_util": snap.get("host_util") or {},
        "schema": snap.get("schema") or "fleet_heartbeat_v1",
    }
    try:
        db.collection(MACHINES).document(mid).set(machine_doc, merge=True)
        db.collection(HEARTBEATS).document(mid).set(hb_doc, merge=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "machine_id": mid}
    return {"ok": True, "machine_id": mid, "health": health, "utc": hb_doc["utc"]}


def append_event(event: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    mid = str(event.get("machine_id") or load_node(root).get("machine_id") or "")
    row = dict(event)
    row.setdefault("utc", _now())
    row["machine_id"] = mid
    try:
        db = firestore_client(root)
        ref = db.collection(EVENTS).document()
        row["event_id"] = ref.id
        ref.set(row)
        return {"ok": True, "event_id": ref.id}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def pull_pending_commands(machine_id: str, *, root: Path | None = None, limit: int = 8) -> list[dict[str, Any]]:
    """Commands targeted at this machine with status queued|pending."""
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter

        db = firestore_client(root)
        q = (
            db.collection(COMMANDS)
            .where(filter=FieldFilter("machine_id", "==", machine_id))
            .where(filter=FieldFilter("status", "in", ["queued", "pending"]))
            .limit(limit)
        )
        out: list[dict[str, Any]] = []
        for doc in q.stream():
            row = doc.to_dict() or {}
            row["id"] = doc.id
            out.append(row)
        return out
    except Exception:  # noqa: BLE001
        return []


def ack_command(
    command_id: str,
    *,
    status: str,
    result: dict[str, Any] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    try:
        db = firestore_client(root)
        db.collection(COMMANDS).document(command_id).set(
            {
                "status": status,
                "result": result or {},
                "acked_utc": _now(),
            },
            merge=True,
        )
        return {"ok": True, "id": command_id, "status": status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "id": command_id}


def write_local_heartbeat_mirror(snap: dict[str, Any], root: Path | None = None) -> Path:
    """Always keep a local mirror even if Firestore is down."""
    from .config import ensure_data_layout

    path = ensure_data_layout(root) / "indexes" / "fleet_heartbeat.json"
    path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
    return path


def enqueue_command(
    *,
    machine_id: str,
    verb: str,
    args: dict[str, Any] | None = None,
    why: str = "",
    root: Path | None = None,
    dedupe_key: str | None = None,
) -> dict[str, Any]:
    """Queue a command for a node agent. Idempotent when ``dedupe_key`` is open."""
    mid = str(machine_id).strip()
    verb_s = str(verb).strip().lower()
    if not mid or not verb_s:
        return {"ok": False, "error": "machine_id_and_verb_required"}
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter

        db = firestore_client(root)
        if dedupe_key:
            existing = (
                db.collection(COMMANDS)
                .where(filter=FieldFilter("machine_id", "==", mid))
                .where(filter=FieldFilter("dedupe_key", "==", dedupe_key))
                .where(filter=FieldFilter("status", "in", ["queued", "pending", "running"]))
                .limit(1)
                .stream()
            )
            for doc in existing:
                return {"ok": True, "id": doc.id, "deduped": True, "status": (doc.to_dict() or {}).get("status")}
        ref = db.collection(COMMANDS).document()
        row = {
            "machine_id": mid,
            "verb": verb_s,
            "args": args or {},
            "why": why,
            "status": "queued",
            "queued_utc": _now(),
            "dedupe_key": dedupe_key or "",
            "source": "fleet_orchestrator",
        }
        ref.set(row)
        return {"ok": True, "id": ref.id, "deduped": False}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def upsert_alert(
    *,
    alert_key: str,
    machine_id: str,
    kind: str,
    detail: str = "",
    retries: int = 0,
    escalate: bool = False,
    clear: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    mid = str(machine_id).strip()
    key = str(alert_key).strip()
    if not mid or not key:
        return {"ok": False, "error": "machine_id_and_alert_key_required"}
    try:
        db = firestore_client(root)
        ref = db.collection(ALERTS).document(f"{mid}__{key}")
        if clear:
            ref.set(
                {
                    "machine_id": mid,
                    "alert_key": key,
                    "kind": kind,
                    "open": False,
                    "cleared_utc": _now(),
                    "detail": detail,
                },
                merge=True,
            )
            return {"ok": True, "cleared": True, "id": ref.id}
        prev = ref.get()
        prev_d = prev.to_dict() if prev.exists else {}
        retry_n = int(prev_d.get("retries") or 0) + int(retries)
        ref.set(
            {
                "machine_id": mid,
                "alert_key": key,
                "kind": kind,
                "detail": detail,
                "open": True,
                "retries": retry_n,
                "escalate": bool(escalate),
                "updated_utc": _now(),
                "opened_utc": prev_d.get("opened_utc") or _now(),
            },
            merge=True,
        )
        return {"ok": True, "id": ref.id, "retries": retry_n, "escalate": escalate}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def list_machines(*, root: Path | None = None) -> list[dict[str, Any]]:
    try:
        db = firestore_client(root)
        return [{"id": d.id, **(d.to_dict() or {})} for d in db.collection(MACHINES).stream()]
    except Exception:  # noqa: BLE001
        return []


def list_heartbeats(*, root: Path | None = None) -> list[dict[str, Any]]:
    try:
        db = firestore_client(root)
        return [{"id": d.id, **(d.to_dict() or {})} for d in db.collection(HEARTBEATS).stream()]
    except Exception:  # noqa: BLE001
        return []
