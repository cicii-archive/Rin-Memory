"""Small command hook and stdio MCP adapter. No model calls or automatic discovery."""
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import time

from . import mcp
from .capture import canonical, submit
from .delivery import render
from .service import profile, request
from .store import Denied, label, safe_text
from .visible import plain_prompt
from .wire import lease

_ERRORS = (KeyError, TypeError, OSError, RuntimeError, ValueError, sqlite3.Error)


def resolve_project(config, cwd):
    actual = canonical(cwd)
    matches = [p for p, root in config["roots"].items() if actual == Path(root)]
    if len(matches) != 1:
        raise Denied("unknown workspace")
    return matches[0]


def workspace(home, config, event=None):
    """Resolve a registered project or ask once, only for a verified user submission."""
    if config.get("rin_roots") and (not config.get("automatic") or set(config["roots"]) != {"A"}):
        raise Denied("Rin folders require a single automatic base project A")
    cwd = canonical(Path.cwd())
    try:
        return resolve_project(config, cwd)
    except Denied:
        if not config.get("rin_roots"):
            raise
    from .roots import locate, register, prompt
    pair = locate(cwd)
    if not pair or home.is_relative_to(pair[0]) or pair[0].is_relative_to(home):
        raise Denied("outside Rin")
    incoming = event and event.get("hook_event_name") == "UserPromptSubmit"
    if incoming:
        from .binding import source
        sid = label(event["session_id"])
        if (event.get("thread_id",sid) != sid or event.get("agent_id") or event.get("parent_thread_id")
                or canonical(event["cwd"]) != cwd or not event.get("prompt")):
            raise Denied("unverified request")
        label(event["turn_id"])
        source(config, cwd, sid, event)
    project = register(home, pair, create=bool(incoming))
    if not project:
        if incoming:
            prompt(home, pair[0])
        raise Denied("pending consent")
    config["roots"][project] = str(cwd)
    return project


def output(name, result):
    text = render(result)
    if not text:
        return {}
    return {"hookSpecificOutput":{"hookEventName":name, "additionalContext":text}}


def write(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False)+"\n").encode("utf8"))
    sys.stdout.buffer.flush()


def note(home, cfg, event, status, **counts):
    if cfg.get("diagnostics"):
        # Only fixed status fields and counts. No transcript or model output.
        with lease(home/"notes.lock", 1):
            with (home/"adapter.jsonl").open("a",encoding="ascii") as f:
                f.write(json.dumps(dict(event=event,status=status,**counts))+"\n")


def question_key(project, sid, text):
    """Trusted controller may pre-approve a reviewed excerpt for just this thread."""
    return sha256(json.dumps([project,sid,text],ensure_ascii=False).encode("utf8")).hexdigest()


def hook(home, config, project, event):
    name = event.get("hook_event_name")
    if name not in ("UserPromptSubmit","Stop","Interrupt","SessionEnd","SessionStart"):
        return None, {}
    if name == "SessionStart" and event.get("source") != "compact":
        return None, {}
    if resolve_project(config,event.get("cwd")) != project:
        raise Denied("workspace mismatch")
    sid = label(event["session_id"])
    if event.get("thread_id",sid) != sid or event.get("agent_id") or event.get("parent_thread_id"):
        raise Denied("ambiguous thread")
    if name == "UserPromptSubmit":
        text = event.get("prompt")
        note(home,config,name,"incoming",turn=bool(event.get("turn_id")),
             timestamp=bool(event.get("timestamp")), transcript=bool(event.get("transcript_path")))
        if not isinstance(text,str) or not text.strip():
            return None, {}
        nonce = label(event.get("turn_id") or secrets.token_hex(16))
        safe = safe_text(text) and plain_prompt(event)
        approved = config.get("reviewed_queries",{})
        epoch = approved.get(question_key(project,sid,text)) if safe and isinstance(approved,dict) else None
    result = {}
    policy = None
    capture = True
    if config.get("automatic"):
        from .binding import bind
        from .approval import allowed
        if name == "UserPromptSubmit":
            from .engine import skip_recall
            permitted = safe and allowed(text, "question") and not skip_recall(text)
            from .roots import offline_marker
            marker = offline_marker(home,sid) if config.get("rin_roots") else home/"offline"
            if not permitted:
                marker.touch()
        policy, capture = bind(home, config, project, sid, event)
        if name == "UserPromptSubmit":
            if permitted and policy["remote"]:
                marker.unlink(missing_ok=True)
            else:
                marker.touch()
            epoch = policy["epoch"] if permitted and policy["remote"] else None
    try:
        counts = submit(home, project, sid, event, policy) if capture else None
        if counts is not None:
            note(home,config,name,"capture",**counts)
    except _ERRORS:
        note(home,config,name,"gap")
        if policy:
            raise
        if name == "Stop":
            print("Rin2: 当前会话有未核实的原文缺口。",file=sys.stderr)
    if name == "UserPromptSubmit":
        result = request(home,project,sid,"user",nonce=nonce,
                         text=text if safe else "拒查",allow_remote=type(epoch) is int,
                         approved_epoch=epoch)
    elif name == "SessionStart":
        result = request(home,project,sid,"compact")
    elif name == "SessionEnd":
        request(home,project,sid,"end")
    elif name == "Interrupt":
        request(home,project,sid,"cancel")
    if result:
        note(home,config,name,"returned",n=len(result.get("items",[])))
    return sid, result


def run(home, mode):
    if (home/"disabled").exists():
        return
    config = profile(home)
    receipt = []
    def dispatch(sid,entry):
        nonlocal project
        project = workspace(home, profile(home))
        started = time.monotonic()
        opts = {}
        if config.get("automatic"):
            from .capture import _grant
            grant = json.loads(_grant(home,sid).read_bytes())
            if grant["sid"]!=sid or grant["project"]!=project:
                raise Denied("unbound reader")
            if grant.get("cwd") and canonical(grant["cwd"]) != canonical(Path.cwd()):
                raise Denied("wrong workspace")
            opts["expected_turn"] = label(grant["active_turn"])
        result = request(home,project,sid,entry,**opts)
        note(home, config, entry, result.get("status"), started=started, elapsed=round(time.monotonic()-started,3),
             batch=result.get("batch"), n=len(result.get("items",[])))
        if result.get("batch"):
            receipt.append((sid,result["batch"]))
        if entry == "tool":
            return json.dumps(output("PostToolUse",result),ensure_ascii=False)
        if rendered := render(result):
            return rendered
        hint = {"timeout":"等待超时", "unavailable":"补查不可用", "denied":"未获读取授权",
                "budget":"本轮证据预算不足，仍有缺口",
                "cancelled":"请求已取消", "stale":"请求已失效", "already_waited":"本轮已等待"}.get(
                    result.get("status"),"暂无新增证据")
        return hint + "。未取得可核实的新原文，不能据此判定从未发生或已经完成。"

    def emit(response):
        try:
            write(response)
        except OSError:
            for sid,batch in receipt:
                request(home,project,sid,"failed",batch=batch)
            raise
        finally:
            receipt.clear()

    project = None
    if mode == "hook":
        try:
            event = json.load(sys.stdin.buffer)
            if not isinstance(event,dict):
                return
            project = workspace(home, config, event)
            sid, result = hook(home,config,project,event)
            if result.get("batch"):
                receipt.append((sid,result["batch"]))
            if result:
                emit(output(event["hook_event_name"], result))
        except _ERRORS as exc:
            note(home,config,"hook","unavailable",reason=type(exc).__name__)
        return
    # A user-level MCP server must still answer initialization outside Rin.
    for line in sys.stdin.buffer:
        try:
            reply = mcp.handle(json.loads(line),dispatch)
            if reply is not None:
                emit(reply)
        except ValueError:
            continue
