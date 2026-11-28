"""Modular fleet capture→label cycle with a versioned receipt.

Stages (callable alone or via ``run_cycle``):
  book → drive → capture_wait → label

Label is **scoped to this cycle's session_ids only**: import → prepare →
optional multichannel/verdict on those farm takes — never the global backlog.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ensure_data_layout
from .fleet_node import machine_id

RECEIPT_VERSION = 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(root: Path, row: dict[str, Any]) -> None:
    path = ensure_data_layout(root) / "work" / "logs" / "fleet_cycle.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def cycles_dir(root: Path | None = None) -> Path:
    d = ensure_data_layout(root) / "indexes" / "fleet_cycles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_cycle_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}_{uuid.uuid4().hex[:8]}"


def write_receipt(receipt: dict[str, Any], *, root: Path | None = None) -> dict[str, str]:
    root = ensure_data_layout(root)
    cid = str(receipt.get("cycle_id") or new_cycle_id())
    receipt = {**receipt, "cycle_id": cid, "receipt_version": RECEIPT_VERSION}
    jpath = cycles_dir(root) / f"{cid}.json"
    latest = cycles_dir(root) / "LATEST.json"
    # Also keep the autonomy-facing report names for the desk.
    auto_j = root / "indexes" / "FLEET_AUTONOMY_REPORT.json"
    auto_m = root / "indexes" / "FLEET_AUTONOMY_REPORT.md"
    paths = {
        "receipt": str(jpath),
        "latest": str(latest),
        "json": str(auto_j),
        "md": str(auto_m),
    }
    receipt["report_paths"] = paths
    payload = json.dumps(receipt, indent=2, default=str) + "\n"
    jpath.write_text(payload, encoding="utf-8")
    latest.write_text(payload, encoding="utf-8")
    auto_j.write_text(payload, encoding="utf-8")
    auto_m.write_text(_receipt_md(receipt), encoding="utf-8")
    _log(root, {"stage": "receipt_written", "cycle_id": cid, "ok": receipt.get("ok"), "paths": paths})
    return paths


def _receipt_md(receipt: dict[str, Any]) -> str:
    book = receipt.get("book") or {}
    drive = receipt.get("drive") or {}
    cap = receipt.get("capture_wait") or {}
    lab = receipt.get("label") or {}
    lines = [
        "# Fleet cycle receipt",
        "",
        f"cycle_id: `{receipt.get('cycle_id')}`",
        f"utc: `{receipt.get('utc')}`",
        f"ok: **{receipt.get('ok')}**",
        f"capture_ok: **{receipt.get('capture_ok')}**",
        f"label_ok: **{receipt.get('label_ok')}**",
        f"machine: `{receipt.get('machine_id')}`",
        f"slot: `{book.get('start_utc')}` → `{book.get('end_utc')}`",
        "",
        "## Errors",
        "",
    ]
    errs = receipt.get("errors") or []
    if errs:
        for e in errs:
            if isinstance(e, dict):
                lines.append(
                    f"- `{e.get('stage')}` `{e.get('code')}` retryable={e.get('retryable')} — {e.get('detail')}"
                )
            else:
                lines.append(f"- {e}")
    else:
        lines.append("- (none)")
    lines += ["", "## Drive / open", ""]
    for row in drive.get("jobs") or []:
        go = row.get("guide_open") if isinstance(row.get("guide_open"), dict) else {}
        lines.append(
            f"- `{row.get('channel_id')}` session=`{row.get('session_id')}` "
            f"status=`{row.get('status')}` place=`{go.get('final_place') or go.get('place')}` "
            f"title=`{go.get('selected_title')}` err=`{row.get('last_error')}`"
        )
    lines += ["", "## Capture", ""]
    for row in cap.get("jobs") or []:
        c = row.get("capture") or {}
        lines.append(
            f"- `{row.get('channel_id')}` audio_s={c.get('audio_seconds')} "
            f"done={c.get('done')} meta_end={c.get('meta_end')}"
        )
    lines += ["", "## Label (scoped)", ""]
    lines.append(f"- wall_sec: {lab.get('wall_sec')}")
    lines.append(f"- session_ids: `{lab.get('session_ids')}`")
    lines.append(f"- take_names: `{lab.get('take_names')}`")
    for row in lab.get("sessions") or []:
        lines.append(
            f"- `{row.get('session_id')}` → take=`{row.get('take_name')}` "
            f"label_status=`{row.get('label_status')}` "
            f"analyze={row.get('analyze_ok')} import={row.get('import_ok')} "
            f"prepare={row.get('prepare_ok')}"
        )
    v = lab.get("verdict") or {}
    lines.append(
        f"- verdict: ok={v.get('ok')} skipped={v.get('skipped')} "
        f"sessions={v.get('sessions')} why={v.get('why') or v.get('error')}"
    )
    lines.append("")
    return "\n".join(lines) + "\n"


def stage_error(
    stage: str,
    code: str,
    *,
    detail: str | None = None,
    retryable: bool = False,
) -> dict[str, Any]:
    return {
        "stage": stage,
        "code": code,
        "detail": detail or code,
        "retryable": retryable,
        "utc": _now_iso(),
    }


def set_meta_label_status(
    session_id: str,
    status: str,
    *,
    root: Path | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stamp authorized_sources meta.json label_status (+ optional fields)."""
    root = ensure_data_layout(root)
    sdir = root / "authorized_sources" / session_id
    meta_path = sdir / "meta.json"
    if not meta_path.is_file():
        return {"ok": False, "session_id": session_id, "error": "missing_meta"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "session_id": session_id, "error": str(exc)}
    if not isinstance(meta, dict):
        return {"ok": False, "session_id": session_id, "error": "meta_not_object"}
    meta["label_status"] = status
    meta["label_status_utc"] = _now_iso()
    if extra:
        meta.update(extra)
    meta_path.write_text(json.dumps(meta, indent=2, default=str) + "\n", encoding="utf-8")
    return {"ok": True, "session_id": session_id, "label_status": status}


def cancel_stale_autonomy_jobs(*, root: Path | None = None) -> list[dict[str, Any]]:
    """Archive failed/orphan autonomy:* jobs so the board stays clean."""
    from .scheduler import cancel_job, list_jobs, load_jobs, save_jobs

    root = ensure_data_layout(root)
    out: list[dict[str, Any]] = []
    # cancel_job only flips scheduled/due — also archive failed orphans.
    data = load_jobs(root)
    dirty = False
    for job in data.get("jobs") or []:
        lab = str(job.get("label") or "")
        st = str(job.get("status") or "")
        if not lab.startswith("autonomy:"):
            continue
        if st in {"failed", "starting"} or (st == "started" and not job.get("session_id")):
            job["status"] = "cancelled"
            job["cancelled_utc"] = _now_iso()
            job["cancel_reason"] = "stale_autonomy_cleanup"
            out.append({"job_id": job.get("job_id"), "status": "cancelled", "was": st})
            dirty = True
        elif st in {"scheduled", "due"}:
            out.append(cancel_job(str(job["job_id"]), root=root))
    if dirty:
        save_jobs(data, root)
    return out


def _ollama_qwen_ready() -> dict[str, Any]:
    """True when Ollama is up and qwen2.5vl (or any qwen*vl) is pulled."""
    try:
        import urllib.request

        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        names = [str(m.get("name") or "") for m in (raw.get("models") or [])]
        qwen = [n for n in names if "qwen" in n.lower() and "vl" in n.lower()]
        if not qwen:
            qwen = [n for n in names if n.startswith("qwen2.5vl") or "qwen2.5vl" in n]
        return {"ok": bool(qwen), "models": qwen or names[:6]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def label_sessions_scoped(
    session_ids: list[str],
    *,
    root: Path | None = None,
    label_budget_min: float = 10.0,
    capture_minutes: float = 6.0,
    run_verdict: bool = True,
    hop_s: float = 30.0,
    full_vision: bool | None = None,
) -> dict[str, Any]:
    """Import → prepare → optional multichannel **only** for these session_ids.

    Does not drain the global prepared backlog. Vision (qwen2.5vl) runs when
    Ollama has the model unless ``full_vision=False``. Acoustic soft-skips if
    torch is missing (use repo ``.venv``).
    """
    from .farm_archive import prepare_take
    from .farm_import import import_session
    from .fleet_label_capacity import rebuild_rollup
    from .fleet_pipeline import analyze_on_lab1

    root = ensure_data_layout(root)
    budget_s = float(label_budget_min) * 60.0
    t0 = time.monotonic()
    rows: list[dict[str, Any]] = []
    take_names: list[str] = []
    errors: list[dict[str, Any]] = []

    for sid in session_ids:
        if time.monotonic() - t0 >= budget_s:
            errors.append(
                stage_error("label", "budget_exhausted", detail=f"stopped before {sid}", retryable=True)
            )
            break
        sdir = root / "authorized_sources" / sid
        meta: dict[str, Any] = {}
        try:
            meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        channel_id = str(meta.get("channel_id") or "") or None
        row: dict[str, Any] = {
            "session_id": sid,
            "channel_id": channel_id,
            "session_dir": str(sdir),
        }

        analyze = analyze_on_lab1(
            sdir,
            capture_machine_id=str(meta.get("node_id") or machine_id(root)),
            channel_id=channel_id,
            capture_minutes=float(meta.get("requested_minutes") or capture_minutes or 0) or capture_minutes,
            root=root,
        )
        row["analyze_ok"] = bool(analyze.get("ok"))
        row["analyze"] = {
            k: analyze.get(k)
            for k in ("ok", "seconds", "qa_ok", "channel_id", "wav", "error", "stamp")
            if analyze.get(k) is not None
        }
        if analyze.get("ok"):
            set_meta_label_status(sid, "analyzed", root=root, extra={"lab1_analyze_utc": _now_iso()})
            row["label_status"] = "analyzed"
        else:
            row["label_status"] = "unlabeled"
            errors.append(
                stage_error(
                    "label",
                    "analyze_failed",
                    detail=str(analyze.get("error") or sid),
                    retryable=True,
                )
            )
            rows.append(row)
            continue

        if time.monotonic() - t0 >= budget_s:
            rows.append(row)
            break

        imported = import_session(sdir, root=root)
        row["import_ok"] = bool(imported.get("ok"))
        row["take_name"] = imported.get("take_name")
        row["take_dir"] = imported.get("take_dir")
        row["import"] = {
            k: imported.get(k)
            for k in ("ok", "skipped", "take_name", "take_dir", "error", "reason")
            if imported.get(k) is not None
        }
        if not imported.get("ok"):
            errors.append(
                stage_error(
                    "label",
                    "import_failed",
                    detail=str(imported.get("error") or sid),
                    retryable=True,
                )
            )
            rows.append(row)
            continue

        take_name = str(imported.get("take_name") or "")
        take_dir = Path(str(imported.get("take_dir") or ""))
        if take_name:
            take_names.append(take_name)

        if time.monotonic() - t0 >= budget_s:
            rows.append(row)
            break

        prepared = prepare_take(take_dir, delete_video=True, purge_stills=False)
        row["prepare_ok"] = bool(prepared.get("ok"))
        row["prepare"] = {
            k: prepared.get(k)
            for k in ("ok", "still_count_local", "actions", "error", "prepared_utc")
            if prepared.get(k) is not None
        }
        if prepared.get("ok"):
            set_meta_label_status(
                sid,
                "prepared",
                root=root,
                extra={
                    "farm_take_name": take_name,
                    "farm_take_dir": str(take_dir),
                    "prepared_utc": prepared.get("prepared_utc") or _now_iso(),
                },
            )
            row["label_status"] = "prepared"
        else:
            errors.append(
                stage_error(
                    "label",
                    "prepare_failed",
                    detail=str(prepared.get("error") or take_name or sid),
                    retryable=True,
                )
            )
        rows.append(row)

    verdict: dict[str, Any] = {
        "skipped": True,
        "why": "no_takes" if not take_names else "budget_or_disabled",
        "sessions": [],
    }
    remaining = budget_s - (time.monotonic() - t0)
    prepared_ok = [r for r in rows if r.get("prepare_ok") and r.get("take_name")]
    if (
        run_verdict
        and prepared_ok
        and remaining > 45
        and all(r.get("analyze_ok") for r in rows if r.get("session_id") in session_ids[: len(rows)])
    ):
        try:
            from .farm_verdict_backfill import run_batches

            names = [str(r["take_name"]) for r in prepared_ok]
            max_batches = max(1, min(len(names), int(remaining // 90) or 1))
            ollama = _ollama_qwen_ready()
            want_vision = full_vision if full_vision is not None else bool(ollama.get("ok"))
            # Need wall clock left for VL; otherwise consensus-only on these takes.
            skip_vision = (not want_vision) or remaining < 120.0 or not ollama.get("ok")
            verdict = run_batches(
                batch=min(2, len(names)),
                max_batches=max_batches,
                hop_s=float(hop_s),
                require_pause=False,
                trigger="fleet_cycle_scoped",
                sessions=names,
                skip_vision=skip_vision,
            )
            verdict = {
                **verdict,
                "vision": {
                    "wanted": want_vision,
                    "skipped": skip_vision,
                    "ollama": ollama,
                    "model": "qwen2.5vl:7b",
                },
            }
            # Stamp sessions that appeared in the scoped pass.
            ran = []
            for tick in verdict.get("results") or []:
                ran.extend(list(tick.get("sessions") or []))
            ran_set = set(str(x) for x in ran)
            for r in rows:
                tn = str(r.get("take_name") or "")
                if tn and tn in ran_set:
                    set_meta_label_status(
                        str(r["session_id"]),
                        "verdict_queued",
                        root=root,
                        extra={"verdict_take": tn, "verdict_utc": _now_iso()},
                    )
                    r["label_status"] = "verdict_queued"
            verdict = {
                **verdict,
                "sessions": names,
                "scoped": True,
                "why": "scoped_takes_only",
            }
        except Exception as exc:  # noqa: BLE001
            verdict = {"ok": False, "error": str(exc), "sessions": take_names, "scoped": True}
            errors.append(
                stage_error("label", "verdict_failed", detail=str(exc), retryable=True)
            )

    # Analyze + import + prepare on every requested session = label_ok.
    # Verdict is best-effort; failure there does not void a prepared take.
    label_ok = bool(session_ids) and len(rows) == len(session_ids) and all(
        r.get("analyze_ok") and r.get("import_ok") and r.get("prepare_ok") for r in rows
    )

    out = {
        "ok": label_ok,
        "budget_min": label_budget_min,
        "wall_sec": round(time.monotonic() - t0, 1),
        "session_ids": list(session_ids),
        "take_names": take_names,
        "sessions": rows,
        "verdict": verdict,
        "errors": errors,
        "capacity": rebuild_rollup(root),
        "verdict_url": "http://127.0.0.1:3020/",
        "note": (
            "Scoped to this cycle only: import→prepare→verdict on these takes. "
            "Disagreements still land on /verdict."
        ),
    }
    _log(root, {"stage": "label_scoped", "ok": out["ok"], "take_names": take_names, "wall_sec": out["wall_sec"]})
    return out
