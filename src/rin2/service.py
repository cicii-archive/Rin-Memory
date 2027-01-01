"""One request-driven engine per explicit Windows profile. No project discovery."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time

from .store import Denied, Message, Store, label
from .wire import lease, send, receive

PROFILE = "profile.json"
ENDPOINT = "endpoint.json"
_ENTRIES = ("user", "tool", "wait", "compact")
_EVENTS = {*_ENTRIES, "append", "end", "cancel", "failed"}
_ADMIN = {"configure", "share", "delete", "retry", "stop", "inspect"}


def initialize(home, projects, *, idle=None, segment_idle=900, port=None,
               manage_model=False, official=False, sync_seconds=.25):
    """Provision a fresh private directory outside all project roots. Does not start anything."""
    home = Path(home).resolve()
    roots, grants = {}, {}
    for project, (path, flags) in projects.items():
        root = Path(path).resolve(strict=True)
        if not root.is_dir() or home.is_relative_to(root) or root.is_relative_to(home):
            raise ValueError("profile must be outside projects")
        if str(root).casefold() in {x.casefold() for x in roots.values()}:
            raise ValueError("ambiguous root")
        roots[label(project)] = str(root)
        if set(flags) - {"recall", "record", "embedding", "remote"} or any(
                type(value) is not bool for value in flags.values()):
            raise ValueError("invalid initial grants")
        grants[project] = flags
    if not roots or not all(math.isfinite(x) and x > 0 for x in
                            [segment_idle, sync_seconds, *([] if idle is None else [idle])]):
        raise ValueError("invalid settings")
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("invalid model endpoint")
    home.mkdir(parents=True, exist_ok=False)
    # Provision atomically before the first time-limited hook. No worker or model yet.
    with closing(Store(home)) as s:
        for project, flags in grants.items():
            s.configure(project, **flags)
    from .roots import setup
    setup(home, base_projects=roots)
    config = dict(roots=roots, legacy_controls=False, idle=idle, segment_idle=segment_idle,
                  port=port, manage_model=manage_model, official=official, sync_seconds=sync_seconds)
    with (home / PROFILE).open("x", encoding="utf8") as f:
        json.dump(config, f)
    return home


def profile(home):
    return json.loads((Path(home) / PROFILE).read_text("utf8"))


def _known(home, project, sid):
    """Cold routing check for callbacks. Never use an unverified client path."""
    path = home / "codex-v2.sqlite3"
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT 1 FROM sessions WHERE project=? AND sid=?", (project, sid)).fetchone()


def _check(req, config, home=None):
    event = req.get("event")
    project = label(req.get("project"))
    if event not in (_EVENTS | _ADMIN):
        raise Denied("unknown route")
    if project not in config["roots"]:
        if not home or not config.get("rin_roots") or not project.startswith("R"):
            raise Denied("unknown project")
        from .roots import enabled, connect
        with closing(connect(home)) as db:
            if not enabled(db, project):
                raise Denied("inactive workspace")
    if event in _EVENTS:
        label(req.get("sid"))
    if event == "user":
        label(req.get("nonce"))
        if not isinstance(req.get("text"), str) or not req["text"].strip():
            raise ValueError("missing prompt")
    if event == "append" and not (req.get("messages") or req.get("gaps")):
        raise ValueError("visible input required")
    return event


def _connect(home):
    """Check both ends before submitting data, including after an unclean exit."""
    conn = None
    try:
        port, token = json.loads((home/ENDPOINT).read_bytes())
        conn = socket.create_connection(("127.0.0.1", port), timeout=1.5)
        key = bytes.fromhex(token)
        nonce = secrets.token_hex(16)
        send(conn, {"nonce": nonce})
        proof = receive(conn)["proof"]
        if not hmac.compare_digest(proof, hmac.digest(key, nonce.encode(), "sha256").hex()):
            raise Denied("stale endpoint")
        return conn, token
    except (ValueError, KeyError, OSError, TypeError, OverflowError):
        if conn:
            conn.close()
        return None


def request(home, project, sid, event, **payload):
    """Local trusted caller. Never retry an operation after sending its body."""
    home = Path(home).resolve()
    req = dict(project=project, sid=sid, event=event, **payload)
    config = profile(home)
    _check(req, config, home)
    if event != "stop" and (home/"disabled").exists():
        raise Denied("profile suspended")
    pair = _connect(home)
    if not pair:
        if event in ("tool", "inspect", "stop", "failed"):
            return {}
        with lease(home/"startup.lock", 8):
            if (home/"disabled").exists():
                raise Denied("profile suspended")
            pair = _connect(home)
            if not pair:
                if event in ("wait", "compact", "end", "cancel") and not _known(home, project, sid):
                    return {}
                entry = Path(__file__).with_name("host.py")
                flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                child = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", str(entry),
                                          "serve", str(home)], cwd=home, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         creationflags=flags, close_fds=True)
                until = time.monotonic()+6
                while time.monotonic() < until and child.poll() is None:
                    pair = _connect(home)
                    if pair:
                        break
                    time.sleep(.02)
                if not pair:
                    if child.poll() is None:
                        child.terminate()
                        child.wait(5)
                    raise RuntimeError("engine startup failed")
                # A long-lived MCP client can outlive several idle shutdowns.
                threading.Thread(target=child.wait, daemon=True, name="reap-rin2").start()
    conn, token = pair
    with conn:
        conn.settimeout(25 if event == "wait" else 8)
        send(conn, dict(req, auth=token))
        reply = receive(conn)
        if "error" in reply:
            raise Denied(reply["error"])
        return reply


class Service:
    def __init__(self, home, config, factory=None):
        # Hooks only need the IPC client. Model imports belong to the owner process.
        from .deepseek import DeepSeek
        from .follow import LPlus
        from .ollama import Ollama
        if factory is None:
            factory = LPlus
        self.home, self.config = home, config
        self.instance = secrets.token_hex(8)
        self.key = secrets.token_bytes(32)
        self.shutdown = threading.Event()
        self.client = Ollama(config["port"]) if config["port"] else None
        if config.get("dedicated"):
            from .dedicated import Dedicated
            self.client = Dedicated(home,config["dedicated"])
        if not (home / "codex-v2.sqlite3").is_file():
            raise Denied("missing provisioned store")
        self.engine = factory(home, embedder=self.client, remote=DeepSeek() if config["official"] else None,
                              auto_index=False, segment_idle=config["segment_idle"],
                              sync_seconds=config["sync_seconds"],
                              **({"automatic": True} if config.get("automatic") else {}))
        self.s = self.engine.s
        if self.s.automatic:
            from .sampling import Recorder
            self.engine.recorder = Recorder(self.s, home)
            if self.engine.graph:
                self.engine.graph.recorder = self.engine.recorder
        if self.engine.graph and self.s.automatic:
            self.engine.graph.blocked = lambda: (self.shutdown.is_set() or (home/"disabled").exists()
                                                or (home/"offline").exists())
            if config.get("rin_roots"):
                from .roots import offline_marker
                self.engine.graph.offline = lambda sid: offline_marker(home, sid).exists()
        if config.get("diagnostics") and self.engine.graph:
            def audit(**meta):
                with (home/"routes.jsonl").open("a",encoding="ascii") as f:
                    f.write(json.dumps(meta)+"\n")
            self.engine.graph.audit = audit
        for project in config["roots"]:
            self.s.policy(project)
        self.engine.auto_index = True
        self.engine.recover()
        self.due = self.next_due()
        self.activity = 0
        self.guard = threading.Lock()

    def next_due(self):
        with self.s.lock:
            at = self.s.db.execute("SELECT min(touched) FROM segments WHERE cause IS NULL").fetchone()[0]
            return at + self.s.segment_idle if at is not None else math.inf

    def dispatch(self, req):
        if self.engine.recorder and req.get("event") in _ENTRIES:
            return self.engine.recorder.dispatch(self.engine, req, self._dispatch)
        return Service._dispatch(self, req)

    def _dispatch(self, req):
        event = _check(req, self.config, self.home)
        if event not in ("stop","inspect") and (self.shutdown.is_set() or (self.home/"disabled").exists()):
            raise Denied("profile stopped")
        p, sid = req["project"], req.get("sid")
        e, s = self.engine, self.s
        if "expected_turn" in req and s.session(p,sid)["nonce"] != req["expected_turn"]:
            raise Denied("stale tool callback")
        if event == "user":
            return e.prompt(p, sid, req["nonce"], req["text"], mode=req.get("mode", "all"),
                            allow_remote=req.get("allow_remote") is True, offline=req.get("offline", False),
                            strategy=req.get("strategy", "mixed"), approved_epoch=req.get("approved_epoch"))
        if event == "tool":
            return e.tool(p, sid)
        if event == "wait":
            return e.wait(p, sid)
        if event == "compact":
            return e.compact(p, sid)
        if event == "append":
            messages = [Message(**entry) for entry in req.get("messages", [])]
            with s.lock:
                if "epoch" in req and s.policy(p)["record_epoch"] != req["epoch"]:
                    raise Denied("stale source grant")
                if s.automatic and req.get("approved_epoch") != s.policy(p)["epoch"]:
                    raise Denied("stale automatic grant")
                if "epoch" in req:
                    for m in messages:
                        if (m.phase == "user" and m.turn and m.stamp is None and s.db.execute(
                                """SELECT 1 FROM messages WHERE sid=? AND phase='user'
                                   AND turn=? AND pos<>?""", (sid,m.turn,m.pos)).fetchone()):
                            raise Denied("replayed prompt at another position")
                ids = e.append(p, sid, messages) if messages else []
                for pos in req.get("gaps", []):
                    s.gap(p, sid, pos)
                return {"ids": ids}
        if event == "end":
            closed = e.finish(p, sid)
            if s.automatic:
                e.cancel(p,sid)
            return {"closed": closed}
        if event == "cancel":
            e.cancel(p, sid)
        elif event == "failed":
            return {"accepted": e.delivery.acknowledge(p, sid, req["batch"], "failed")}
        elif event == "configure":
            s.configure(p, **req["grants"])
        elif event == "share":
            s.share(p, req["dst"], req["enabled"])
        elif event == "delete":
            s.delete(p, req["mid"])
        elif event == "retry":
            e.recover()
        elif event == "stop":
            with e.signal:
                if (self.home/"disabled").exists():
                    for project in self.config["roots"]:
                        s.configure(project)
                e.closed = True
                e.signal.notify_all()
            self.shutdown.set()
        elif event == "inspect":
            with s.lock:
                return dict(busy=e.busy(), errors=dict(e.workers.errors),
                            sampling_errors=e.recorder.errors if e.recorder else None,
                            messages=s.db.execute("SELECT count(*) FROM messages WHERE project=?", (p,)).fetchone()[0],
                            vectors=s.db.execute("SELECT count(*) FROM vectors JOIN messages USING(mid) WHERE project=?", (p,)).fetchone()[0],
                            ready=s.db.execute("SELECT count(*) FROM segments JOIN sessions USING(sid) WHERE project=? AND ready", (p,)).fetchone()[0],
                            graph_over_limit=s.db.execute("""SELECT count(*) FROM segments g JOIN sessions USING(sid)
                                WHERE project=? AND NOT g.ready AND g.size>? AND NOT (? AND g.first_pos=g.last_pos) AND EXISTS(
                                  SELECT 1 FROM messages m WHERE m.seg=g.seg AND m.external)""",
                                (p, e.graph.max_chars, s.automatic)).fetchone()[0] if e.graph else 0)
        return {"ok": True}

    def handle(self, conn):
        with conn:
            conn.settimeout(2)
            try:
                nonce = receive(conn)["nonce"]
                if not isinstance(nonce, str) or len(nonce) != 32:
                    return
                send(conn, {"proof": hmac.digest(self.key, nonce.encode(), "sha256").hex()})
                req = receive(conn)
                if not hmac.compare_digest(req.pop("auth"), self.key.hex()):
                    return
                reply = self.dispatch(req)
                event = req["event"]
                if event in ("append", "end", "compact"):
                    self.due = self.next_due()
                if event != "inspect":
                    with self.guard:
                        self.activity += 1
                with self.s.lock:
                    if event != "stop" and (self.home/"disabled").exists():
                        raise Denied("withdrawn")
                    if reply.get("items"):
                        p, sid = req["project"], req["sid"]
                        state = self.s.session(p, sid)
                        if (state["mode"] == "off" or
                            not all(self.s.get(p, r["id"], mode=state["mode"]) for r in reply["items"]) or
                            not self.s.db.execute("""SELECT 1 FROM history WHERE sid=? AND turn=?
                                AND batch=? AND visible AND status='unknown'""",
                                (sid, state["turn"], reply["batch"])).fetchone()):
                            raise Denied("withdrawn")
                    try:
                        send(conn, dict(reply, instance=self.instance, pid=os.getpid()))
                    except OSError:
                        if reply.get("batch"):
                            self.engine.delivery.acknowledge(p, sid, reply["batch"], "failed")
                        raise
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
                try:
                    send(conn, {"error": type(error).__name__})
                except OSError:
                    pass

    def loop(self, listener):
        idle = self.config["idle"]
        until, previous = None, 0
        pending = set()
        with ThreadPoolExecutor(max_workers=12, thread_name_prefix="ipc") as workers:
            while not self.shutdown.is_set():
                if time.time() >= self.due:
                    if self.s.expire():
                        self.engine.workers.resume(vectors=False)
                    self.due = self.next_due()
                pending = {job for job in pending if not job.done()}
                with self.guard:
                    current = self.activity
                if current != previous or self.engine.busy():
                    until = None
                previous = current
                if idle is not None and until is None and not pending and not self.engine.busy():
                    until = time.monotonic() + idle
                if until is not None and time.monotonic() >= until and not pending:
                    break
                listener.settimeout(.08)
                try:
                    conn, _ = listener.accept()
                except TimeoutError:
                    continue
                if len(pending) >= 48:
                    conn.close()
                else:
                    pending.add(workers.submit(self.handle, conn))

    def close(self):
        self.engine.close()
        if self.config.get("dedicated"):
            self.client.close()
            return
        if self.client and self.config["manage_model"]:
            from .ollama import Unavailable
            try:
                self.client.unload()
            except Unavailable:
                pass


def serve(home, factory=None):
    home = Path(home)
    with lease(home/"engine.lock", 5), socket.socket() as listener:
        service = Service(home, profile(home), factory)
        endpoint = home / ENDPOINT
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(32)
            tmp = home/"endpoint.tmp"
            tmp.write_text(json.dumps([listener.getsockname()[1], service.key.hex()]), encoding="ascii")
            tmp.replace(endpoint)
            service.loop(listener)
        finally:
            endpoint.unlink(missing_ok=True)
            listener.close()
            service.close()
