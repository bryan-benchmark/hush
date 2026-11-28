"""A missed channel emails after 15 minutes, and not before."""

import json
from datetime import datetime, timedelta, timezone

from tools.windows_lab import schedule_walk as sw


def test_channel_miss_waits_15_minutes(tmp_path, monkeypatch):
    sent = []

    def _notify(event, **kwargs):
        sent.append({"event": event, **kwargs})
        return {"ok": True}

    monkeypatch.setattr("tools.windows_lab.notify.notify", _notify)
    kwargs = dict(
        parent="US ABC SECTION",
        child="Texas at Texas A&M",
        detail="no_allowed_row",
        root=tmp_path,
    )
    sw._email_missing("Nougat32", **kwargs)
    assert sent == []

    path = sw._miss_state_path(tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    key = "Nougat32:US ABC SECTION:Texas at Texas A&M"
    state[key]["since"] = (
        datetime.now(timezone.utc) - timedelta(minutes=16)
    ).isoformat()
    state[key]["alerted"] = False
    path.write_text(json.dumps(state), encoding="utf-8")

    sw._email_missing("Nougat32", **kwargs)
    assert len(sent) == 1
    assert sent[0]["event"] == "schedule_channel_missing"
    assert sent[0]["channels"] == "email"
    assert sent[0]["force"] is False
