"""Validate the host-provided source. Never discover threads or read legacy messages."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from .capture import _boundary, _grant, _PAUSE, _RESUME, _save, canonical
from .store import Denied, label, safe_text
from .wire import lease


def controls(root, sid, tid, text):
    """Share only the legacy archive's pause intervals and explicit turn vetoes."""
    import archive
    import rawlog
    with archive.connect(root/"archive", write=True, existing=True) as db:
        rawlog.tables(db)
        legacy = rawlog.thread(db, "Codex", sid)["sid"]
        if text and (_PAUSE.search(text) or _RESUME.fullmatch(text) or not safe_text(text)):
            fresh = db.execute("INSERT OR IGNORE INTO raw_skips VALUES(?,?)", (legacy, tid)).rowcount
            if fresh and _PAUSE.search(text) and not rawlog.paused(db):
                db.execute("INSERT INTO raw_pauses VALUES(?,NULL)", (rawlog.utc(),))
            elif fresh and _RESUME.fullmatch(text):
                db.execute("UPDATE raw_pauses SET stop=? WHERE stop IS NULL", (rawlog.utc(),))
        return (bool(rawlog.paused(db)), db.execute("SELECT max(stop) FROM raw_pauses").fetchone()[0],
                [r[0] for r in db.execute("SELECT turn FROM raw_skips WHERE sid=?", (legacy,))])


def source(cfg, root, sid, event):
    path = canonical(event["transcript_path"])
    if (not path.is_relative_to(canonical(cfg["codex_home"])/"sessions")
            or not path.name.endswith("-"+sid+".jsonl")):
        raise Denied("invalid source")
    with path.open("rb") as stream:
        first = json.loads(stream.readline())
        origin = first.get("payload", {})
        if (first.get("type") != "session_meta" or origin.get("id") != sid
                or canonical(origin["cwd"]) != root
                or isinstance(origin.get("source"), dict) and "subagent" in origin["source"]):
            raise Denied("invalid origin")
    return path


def bind(home, cfg, project, sid, event):
    incoming = event["hook_event_name"] == "UserPromptSubmit"
    tid = label(event["turn_id"]) if incoming else None
    root = canonical(cfg["roots"][project])
    path = source(cfg, root, sid, event)
    with path.open("rb") as stream:
        grant = _grant(home, sid)
        with lease(grant.with_suffix(".lock"), 2):
            with closing(sqlite3.connect((home/"codex-v2.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                policy = dict(db.execute("SELECT * FROM projects WHERE project=?", (project,)).fetchone())
            meta = json.loads(grant.read_bytes()) if grant.exists() else None
            if meta and (meta["project"], meta["sid"], meta["file"]) != (project, sid, str(path)):
                raise Denied("changed source")
            if not incoming and not meta:
                raise Denied("missing prompt binding")
            text = event.get("prompt") if incoming else None
            if cfg.get("rin_roots") and project != "A":
                from .roots import controls as project_controls
                pause = bool(text and _PAUSE.search(text))
                resume = bool(text and _RESUME.fullmatch(text))
                paused, resumed = project_controls(home, project, pause, resume)
                skipped = [tid] if text and (pause or resume or not safe_text(text)) else []
            else:
                paused, resumed, skipped = controls(root, sid, tid, text)
            if not meta or meta["epoch"] != policy["record_epoch"] or meta.get("resumed") != resumed:
                if not incoming:
                    return policy, False
                # A prompt event precedes its completed transcript item. Ignore every older byte.
                offset = stream.seek(0, 2)
                meta = dict(project=project, sid=sid, file=str(path), epoch=policy["record_epoch"],
                            offset=offset, boundary=_boundary(stream, offset), pos=meta["pos"] if meta else 0,
                            resumed=resumed, await_user=tid)
            meta["cwd"] = str(root)
            meta["skip"] = sorted(set(meta.get("skip", ())).union(skipped))
            if incoming and meta.get("await_user") and meta["await_user"]!=tid:
                # A missing completed user item must not block every later turn.
                meta["await_user"] = tid
                meta["missed_start"] = True
            if incoming:
                meta["active_turn"] = tid
                meta.pop("submitted",None)
                if paused or tid in meta["skip"]:
                    # Suppress this prompt without changing the persisted grant.
                    policy["remote"] = False
                if policy["record"] and not paused and tid not in skipped and safe_text(event["prompt"]):
                    meta["submitted"] = [tid, sha256(event["prompt"].encode()).hexdigest(), policy["epoch"]]
            _save(grant, meta)
            return policy, bool(policy["record"] and not paused)
