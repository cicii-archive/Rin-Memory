"""User-approved physical Rin trees. Only the host's current workspace is inspected."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from .capture import canonical
from .store import Denied
from .wire import lease


def offline_marker(home, sid):
    return home/("offline-"+sha256(sid.encode()).hexdigest())


def locate(path):
    try:
        actual = canonical(path)
        if not actual.is_dir() or str(actual).startswith("\\\\"):
            return None
        for root in (*reversed(actual.parents), actual):
            if root.name.lower() == "rin":
                parts = actual.relative_to(root).parts
                return root, root / parts[0] if parts else root
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def identity(root):
    # Directory recreation at the same path must not inherit consent.
    st = root.stat()
    if not st.st_ino:
        raise Denied("no stable directory identity")
    return sha256(json.dumps([str(root).lower(), st.st_dev, st.st_ino,
                              getattr(st, "st_birthtime_ns", None)]).encode()).hexdigest()


def connect(home):
    db = sqlite3.connect((home/"codex-v2.sqlite3").as_uri()+"?mode=rw", uri=True, timeout=3)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def setup(home, *, base_projects=()):
    """A NULL token stores controls for a configured project, never a folder grant."""
    with closing(connect(home)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS rin_roots(
            token TEXT PRIMARY KEY, state TEXT NOT NULL) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS rin_projects(
            project TEXT PRIMARY KEY REFERENCES projects, token TEXT REFERENCES rin_roots,
            paused INTEGER DEFAULT 0, resumed INTEGER DEFAULT 0) WITHOUT ROWID""")
        db.executemany("INSERT INTO rin_projects(project,token) VALUES(?,NULL) "
                       "ON CONFLICT(project) DO NOTHING", ((p,) for p in base_projects))


def state(db, token):
    row = db.execute("SELECT state FROM rin_roots WHERE token=?", (token,)).fetchone()
    return row[0] if row else None


def decide(home, token, choice):
    """Explicit user decision only. Revoke both directions without deleting messages."""
    if choice not in ("local", "remote", "deny", "ask"):
        raise ValueError("unknown decision")
    with closing(connect(home)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = state(db, token)
        if previous == choice:
            return
        if choice in ("local", "remote") and previous not in (None, "ask"):
            raise Denied("reset before granting access")
        db.execute("""INSERT INTO rin_roots VALUES(?,?) ON CONFLICT(token)
                      DO UPDATE SET state=excluded.state""", (token, choice))
        if previous not in ("local", "remote"):
            return
        for project, in db.execute("SELECT project FROM rin_projects WHERE token=?", (token,)).fetchall():
            # Invalidate running walks and queued deliveries, not peers' own
            # per-message export approvals (their source policy hasn't changed).
            db.execute("""UPDATE sessions SET generation=generation+1,mode='off'
                          WHERE project=? OR project IN (SELECT dst FROM shares WHERE src=?)""",
                       (project, project))
            db.execute("""DELETE FROM active WHERE sid IN (SELECT sid FROM sessions
                          WHERE project=? OR project IN (SELECT dst FROM shares WHERE src=?))""",
                       (project,project))
            db.execute("DELETE FROM shares WHERE src=? OR dst=?", (project, project))
            db.execute("""UPDATE projects SET record=0,recall=0,embedding=0,remote=0,
                          epoch=epoch+1,record_epoch=record_epoch+1 WHERE project=?""", (project,))
        db.execute("DELETE FROM rin_projects WHERE token=?", (token,))


def register(home, pair, *, create):
    root, project_path = pair
    token = identity(root)
    project = "R"+sha256((token+"\0"+str(project_path).lower()).encode()).hexdigest()[:32]
    with closing(connect(home)) as db, db:
        choice = state(db, token)
        if choice in (None, "ask"):
            return None
        if choice not in ("local", "remote"):
            raise Denied("root declined")
        if enabled(db, project):
            return project
        if not create:
            raise Denied("not registered")
        db.execute("BEGIN IMMEDIATE")
        if choice not in ("local", "remote") or state(db, token) != choice or identity(root) != token:
            raise Denied("changed grant")
        if not enabled(db, project):
            old = db.execute("SELECT token FROM rin_projects WHERE project=?", (project,)).fetchone()
            if old:
                raise Denied("disabled or ambiguous workspace")
            db.execute("""INSERT INTO projects(project,record,recall,embedding,remote)
                          VALUES(?,1,1,1,?) ON CONFLICT(project) DO UPDATE SET
                          record=1,recall=1,embedding=1,remote=excluded.remote""",
                       (project, int(choice == "remote")))
            db.execute("INSERT OR IGNORE INTO rin_projects(project,token) VALUES(?,?)", (project, token))
            # Add only this new member. Never recreate removed edges between peers.
            for peer, in db.execute("""SELECT 'A' UNION SELECT r.project FROM rin_projects r
                    JOIN projects p USING(project) WHERE r.token IS NOT NULL AND r.project<>? AND p.recall""", (project,)):
                db.executemany("INSERT OR IGNORE INTO shares(src,dst) VALUES(?,?)",
                               [(peer, project), (project, peer)])
        return project


def enabled(db, project):
    return bool(db.execute("""SELECT 1 FROM rin_projects JOIN rin_roots USING(token)
        JOIN projects USING(project) WHERE project=? AND state IN ('local','remote')
        AND (record OR recall)""", (project,)).fetchone())


def controls(home, project, pause, resume):
    with closing(connect(home)) as db, db:
        if pause or resume:
            db.execute("""UPDATE rin_projects SET resumed=resumed+(paused AND ?),paused=?
                          WHERE project=?""", (resume, pause, project))
        row = db.execute("SELECT paused,resumed FROM rin_projects WHERE project=?", (project,)).fetchone()
        if not row:
            raise Denied("unregistered workspace")
        return row


def prompt(home, root):
    # Never block the hook or send a proposed grant through a model.
    subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).with_name("host.py")),
                      "consent", str(home), str(root), identity(root)], cwd=home,
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def consent(home, root, token):
    import tkinter as tk
    from tkinter import ttk
    if locate(root) != (root,root) or identity(root) != token:
        return
    with lease(home/("ask-"+token+".lock"), 0), closing(connect(home)) as db:
        if state(db,token) not in (None,"ask"):
            return
        window = tk.Tk()
        window.title("Rin 记忆  ·  新工作区授权")
        frame = ttk.Frame(window, padding=24)
        frame.pack()
        def line(text, **kw):
            ttk.Label(frame, text=text, wraplength=500, justify="left", **kw).pack(anchor="w", pady=6)
        line("允许此目录和全部子项目使用 Rin 记忆？", font=("Microsoft YaHei UI", 13, "bold"))
        line(str(root))
        line("同意后，从下一次提问开始，本机记录符合条件的对话原文并建立本地索引。"
             "目录下所有项目（包括未来新增项目）将与基础项目 A和其他已授权根目录双向共享可召回的历史原文。"
             "请仅选择可信的个人目录。不会补录此前的聊天。")
        remote = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, variable=remote, text="另允许 DeepSeek 官方 API 处理本目录的合格片段").pack(anchor="w")
        line("仅用于建图和多跳检索。未勾选时本目录只在本地处理，不影响其他项目已有授权。")
        buttons = ttk.Frame(frame)
        buttons.pack(anchor="e", pady=8)
        def finish(choice):
            if identity(root) == token and not (home/"disabled").exists():
                decide(home, token, choice)
            window.destroy()
        ttk.Button(buttons, text="不接入", command=lambda:finish("deny")).pack(side="left", padx=6)
        ttk.Button(buttons, text="确认接入", command=lambda:finish("remote" if remote.get() else "local")).pack(side="left")
        window.mainloop()
