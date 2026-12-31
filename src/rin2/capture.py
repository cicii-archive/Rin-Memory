"""Opt-in current-thread capture by the Codex adapter, outside the engine."""
from contextlib import closing
from hashlib import sha256
import re
import sqlite3
import json
from pathlib import Path

from .service import profile, request
from .store import Denied, Message, capture_eligible, label, safe_text
from .visible import decode, plain_prompt
from .wire import lease


def canonical(value):
    if not isinstance(value, (Path, str)) or not value:
        raise Denied("missing path")
    path = Path(value)
    if not path.is_absolute() or str(path).startswith(("\\\\.\\", "\\\\?\\UNC\\")):
        raise Denied("expected local absolute path")
    plain = Path(str(path).removeprefix("\\\\?\\"))
    if str(plain).startswith("\\\\"):
        raise Denied("network paths disabled")
    resolved = plain.resolve(strict=True)
    if not path.samefile(resolved):
        raise Denied("ambiguous path")
    return resolved


def _grant(home, sid):
    return home/("capture-"+sha256(label(sid).encode()).hexdigest()+".json")


def _record_epoch(home, project):
    path = home / "codex-v2.sqlite3"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        row = db.execute("SELECT record_epoch FROM projects WHERE project=? AND record", (project,)).fetchone()
    if not row:
        raise Denied("recording not enabled")
    return row[0]


def permit(home, project, sid, transcript):
    """Trusted controller only, for one explicitly approved new Codex thread."""
    config = profile(home)
    if project not in config["roots"]:
        raise Denied("unknown project")
    # A new thread gets a path before its first durable event creates the file.
    # Reserve that exact path now. Recheck physical location and header on every read.
    allowed = canonical(config["codex_home"])/"sessions"
    path = Path(str(transcript).removeprefix("\\\\?\\"))
    if (not path.is_absolute() or ".." in path.parts or not path.is_relative_to(allowed)
            or not path.name.endswith("-"+label(sid)+".jsonl")):
        raise Denied("unapproved transcript")
    epoch = _record_epoch(home, project)
    grant = _grant(home, sid)
    with grant.open("x", encoding="utf8") as stream:
        json.dump(dict(project=project, sid=sid, file=str(path), epoch=epoch, offset=0, pos=0), stream)


def _boundary(stream, offset):
    stream.seek(max(0,offset-512))
    data = stream.read(min(offset,512))
    if stream.tell() != offset:
        raise Denied("shortened transcript")
    return sha256(data).hexdigest()


_PAUSE = re.compile(r"(?:暂停|停止)(?:自动)?(?:记录|归档|存档|记忆|保存对话)")
_RESUME = re.compile(r"\s*(?:请)?恢复(?:自动)?(?:记录|归档|存档|记忆|保存对话)[。！!\s]*")


def _save(grant, meta):
    tmp = grant.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta),encoding="utf8")
    tmp.replace(grant)


def submit(home, project, sid, event, policy=None):
    grant = _grant(home, sid)
    if not grant.exists():
        return None
    with lease(grant.with_suffix(".lock"), 2):
        cfg = profile(home)
        meta = json.loads(grant.read_bytes())
        if meta["epoch"] != _record_epoch(home, project):
            raise Denied("expired capture grant")
        path = canonical(meta["file"])
        if cfg.get("rin_roots") and project != "A":
            from .roots import locate, register
            root = canonical(meta["cwd"])
            pair = locate(root)
            if not pair or register(home, pair, create=False) != project:
                raise Denied("changed workspace")
        else:
            root = canonical(cfg["roots"][project])
        if (meta["project"] != project or meta["sid"] != sid or
                path != Path(meta["file"]) or
                not path.is_relative_to(canonical(cfg["codex_home"])/"sessions") or
                not path.name.endswith("-"+sid+".jsonl") or
                canonical(event.get("cwd")) != root or event.get("session_id") != sid or
                (event.get("transcript_path") and canonical(event["transcript_path"]) != path)):
            raise Denied("conflicting origin")
        incoming = event["hook_event_name"] == "UserPromptSubmit" and isinstance(event.get("prompt"), str)
        start = incoming and plain_prompt(event) and event.get("turn_id") and event.get("transcript_path")
        if not policy and incoming and _PAUSE.search(event["prompt"]):
            meta["paused"] = True
            _save(grant, meta)
        resume = False
        if not policy and start and _RESUME.fullmatch(event["prompt"]):
            # Controls may never produce a message row. Keep only their turn IDs
            # in the current grant, including resume requests while already active.
            tid = label(event["turn_id"])
            seen = meta.setdefault("resume_turns", [])
            if tid not in seen:
                seen.append(tid)
                resume = meta.get("paused", False)
            elif not meta.get("paused"):
                start = False
        if meta.get("paused") and not resume:
            return dict(saved=0,gaps=0,position=meta["pos"],paused=True)
        with path.open("rb") as stream:
            first = json.loads(stream.readline())
            origin = first.get("payload", {})
            if (first.get("type") != "session_meta" or origin.get("id") != sid or
                    canonical(origin.get("cwd")) != root or
                    isinstance(origin.get("source"), dict) and "subagent" in origin["source"]):
                raise Denied("invalid transcript header")
            if meta["offset"] and _boundary(stream, meta["offset"]) != meta["boundary"]:
                raise Denied("changed transcript")
            offset = stream.tell()
            pos = meta["pos"]
            missed = []
            messages = []
            if meta.pop("missed_start", False):
                pos += 1
                missed.append(pos)
            # Whole-turn vetoes survive restarts. A local content filter only
            # creates a gap at that position, even across multiple callbacks.
            prior = meta.get("skip")
            skip = {prior} if isinstance(prior, str) else set(prior or ())
            if incoming and event.get("turn_id") and (
                    not plain_prompt(event) or not safe_text(event["prompt"])):
                skip.add(label(event["turn_id"]))
            if resume:
                # Never parse or backfill the paused interval. One explicit gap
                # stands for an unknown number of skipped items.
                pos += 1 + int(bool(meta.pop("staged",None)))
                missed.append(pos)
                skip.add(label(event["turn_id"]))
                offset = stream.seek(0,2)
                meta.update(paused=False,await_user=True)
            elif meta.get("await_user") is True:
                if not start or event["turn_id"] in skip:
                    return dict(saved=0,gaps=0,position=pos)
                meta["await_user"] = label(event["turn_id"])
            while not resume and (line := stream.readline()):
                if not line.endswith(b"\n"):
                    break
                offset = stream.tell()
                if meta.get("await_user") and meta["await_user"].encode("utf8") not in line:
                    continue
                decoded = decode(json.loads(line), sid)
                if decoded is None:
                    continue
                _, turn, phase, stamp, body = decoded
                if meta.get("await_user"):
                    if meta["await_user"] != turn or phase != "user":
                        continue
                    del meta["await_user"]
                if not policy and phase=="user" and body and _PAUSE.search(body):
                    meta["paused"] = True
                    break
                if meta.get("interrupted_turn") == turn and phase == "user":
                    # A late transcript confirms the already committed pre-interrupt
                    # prompt. Its original position is just before the explicit gap.
                    if not capture_eligible(body):
                        raise Denied("unconfirmed interrupted prompt")
                    messages.append(vars(Message(meta.pop("interrupted_pos"),turn,"user",body,stamp)))
                    del meta["interrupted_turn"]
                    meta["last_user"] = turn
                    continue
                if meta.get("staged"):
                    if turn != meta["staged"] or phase != "user" or not capture_eligible(body):
                        raise Denied("unconfirmed submitted prompt")
                    del meta["staged"]
                if phase == "user":
                    meta["last_user"] = turn
                    # Only a verified user message grants scope. A rejected
                    # reply affects that item alone, even across callbacks.
                    meta.pop("reply_scope", None)
                pos += 1
                if body is None or not capture_eligible(body, phase=phase) or turn in skip:
                    if phase == "user" and body and not safe_text(body):
                        skip.add(turn)
                    missed.append(pos)
                    continue
                external = False
                if policy and policy["remote"] and policy["recall"]:
                    from .approval import allowed
                    from .engine import skip_recall
                    # A reply can repeat the question. Bind it to a verified,
                    # shareable user item, including across separate callbacks.
                    scope = [turn, policy["epoch"]]
                    if phase == "user":
                        if (meta.get("submitted") == [turn, sha256(body.encode()).hexdigest(), policy["epoch"]]
                                and not skip_recall(body) and allowed(body, "graph")):
                            meta["reply_scope"] = scope
                            external = True
                    elif meta.get("reply_scope") == scope:
                        external = allowed(body, "graph", phase=phase)
                msg = Message(pos, turn, phase, body, stamp, external)
                msg.check()
                messages.append(vars(msg))
            if (not policy and start and not meta.get("paused") and event["turn_id"] != meta.get("last_user")
                    and capture_eligible(event["prompt"])):
                # Reserve the next stable source position. The transcript cursor
                # advances only when the completed item confirms this exact text.
                turn = label(event["turn_id"])
                if meta.get("staged") not in (None,turn):
                    raise Denied("previous prompt still unconfirmed")
                if turn not in skip:
                    messages.append(vars(Message(pos+1,turn,"user",event["prompt"])))
                    meta["staged"] = turn
            if event["hook_event_name"] == "Interrupt" and meta.get("interrupted") != offset:
                # A committed prompt can outlive an interrupted turn.
                if meta.get("staged"):
                    pos += 1
                    meta["interrupted_turn"] = meta.pop("staged")
                    meta["interrupted_pos"] = pos
                    meta["last_user"] = meta["interrupted_turn"]
                pos += 1
                missed.append(pos)
                meta["interrupted"] = offset
            if messages or missed:
                pending = missed.copy()
                for start in range(0, len(messages) or 1, 64):
                    chunk = messages[start:start+64]
                    response = request(home,project,sid,"append",messages=chunk,gaps=pending,
                                       epoch=meta["epoch"], approved_epoch=policy["epoch"] if policy else None)
                    if len(response.get("ids",[])) != len(chunk):
                        raise RuntimeError("incomplete commit")
                    pending = []
            meta.update(pos=pos, offset=offset, boundary=_boundary(stream,offset), skip=sorted(skip))
            _save(grant,meta)
            return dict(saved=len(messages), gaps=len(missed), position=pos)
