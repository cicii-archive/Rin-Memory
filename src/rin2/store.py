"""Local authority. Only trusted adapters may change grants or submit source text."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from pathlib import Path
import sqlite3
import threading
import time

from .index import terms, literal


class Denied(PermissionError):
    pass


class Conflict(ValueError):
    pass


_LABEL = re.compile(r"[\w.:-]{1,128}")
_SECRET = re.compile(
    r"sk-[\w-]{10,}|bearer\s+\S{6,}|-----BEGIN .*PRIVATE KEY|"
    r"(?:密码|口令|验证码|密钥|api[_ -]?key|password|access[_ -]?token|secret)"
    r"\s*(?:是|为|[=:：]|\s)\s*\S+", re.I
)
_PRIVATE = re.compile(
    r"病历|就诊|诊断书|身份证|银行卡|工资|住址|私人电话|手机号|隐私(?!保护|过滤|规则)|亲密|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+|[a-zA-Z]:[\\/]|https?://|"
    r"验证码|密码|密钥|私密|第三方|<environment_context>|<tool_output>"
)
# These broader exceptions are for local capture only.
_POLICY_TERMS = re.compile(
    r"隐私(?=风险|保护|规则|设置|政策|安全|过滤|检查|边界|合规|限制|控制|问题|策略)|"
    r"第三方(?=服务|接口|依赖|工具|库|平台|模型|供应商)|"
    r"(?:拦截|排除|过滤|脱敏|保护|禁止外发)(?:第三方)?(?:个人|私人|隐私)?信息|"
    r"第三方(?:个人|私人|隐私)?信息(?=(?:仍然|仍|一律|必须|需要|会|要)?(?:拦截|排除|过滤|脱敏|不外发))"
)
_NO_RECORD = re.compile(
    r"拒记|跳过(?:本轮|这轮)?(?:记录|归档)|(?:不(?:要|许|准|能|得|用|可|允许)?|禁止|(?<!识)别|请勿|暂停|停止)(?:再)?(?:自动)?"
    r"(?:记(?!得)|入库|存档|归档|"
    r"保存|写入记忆|存入记忆|存(?!在|储器))|"
    # Also recognize verb-final Chinese requests and English chat-specific vetoes.
    r"(?:不要|不用|不许|不准|禁止|请勿|(?<!识)别|勿)\s*(?:再)?(?:自动|帮我)?\s*(?:把|将)\s*"
    r"(?:(?:我们|我)(?:刚才|刚刚)?(?:(?:说|发)的|的)|刚才的?|刚刚的?)?"
    r"(?:[这那本该](?:一)?[句段条次轮个份]?|它)?(?:话|聊天记录|消息|内容|对话|聊天|谈话|信息|发言|事情|事|交流|记录)?"
    r"\s*(?:永久|长期|自动)?(?:记(?!得)|保存|存入|存下|存档|归档|入库|写[入进](?:长期)?记忆)|"
    r"(?i:(?<![a-z])(?<!\bi )(?<!\bwe )(?:do\s+not|don['’]t|never)\s+"
    r"(?:save|store|record|log|archive|retain|memorize|remember)\s+"
    r"(?:(?:(?:this|that|the|our|my|these|those)\s+)?"
    r"(?:messages?|chats?|conversations?|turns?|replies|reply|discussion|prompts?|texts?)\b|"
    r"what\s+(?:i|we)\s+(?:just\s+)?(?:said|wrote|sent)\b|"
    r"(?:any of )?(?:this|that|it)\b(?:(?!\s+[a-z])|\s+(?:in|to)\s+(?:your\s+)?memory\b)))"
)
_LOCAL_ONLY = re.compile(
    r"离线|保密|(?:仅|只)(?:用|在)?本地|(?:不(?:要|许|准|能|可|得|允许)?|别|禁止|请勿)"
    r"(?:再)?(?:外发|上传|联网|调用外部|发给外部|发到外部|发送给外部|发往外部|发给模型)"
)
_RULE_EXPLANATION = re.compile(
    r"(?<!\w)(?:当|如果|若)?用户(?:明确)?拒绝外发时[，,]?"
    r"(?:仍然|仍|应|会)?(?:保护整轮(?:对话)?|整轮(?:禁止|不再|不)外发)(?=$|[。！!；;\n])"
)


def control_text(body, phase):
    # Only the control checks see this view. Inspect data on the full original.
    if phase in ("commentary", "final"):
        return _RULE_EXPLANATION.sub("。", body)
    return body


def safe_text(body, *, phase="user"):
    # Only the user can issue a recording veto. The capture adapter still
    # excludes every reply belonging to a vetoed turn.
    return (isinstance(body, str) and 0 < len(body) <= 262144 and bool(body.strip())
            and not re.search(r"[\x00\ud800-\udfff]", body)
            and not _SECRET.search(body)
            and (phase in ("commentary", "final") or not _NO_RECORD.search(body)))


def capture_eligible(body, *, phase="user"):
    return safe_text(body, phase=phase) and not _PRIVATE.search(_POLICY_TERMS.sub(" ", body))


def exportable(body, *, phase="user"):
    # This is an additional veto. It never grants permission to share text.
    return (safe_text(body) and not _PRIVATE.search(body)
            and not _LOCAL_ONLY.search(control_text(body, phase)))


def label(value):
    if not isinstance(value, str) or not _LABEL.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def utc():
    return datetime.now(timezone.utc).isoformat()


def source_id(project, sid, pos):
    return "M" + hashlib.sha256(f"codex\0{project}\0{sid}\0{pos}".encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Message:
    pos: int
    turn: str | None
    phase: str
    body: str
    stamp: str | None = None
    # The caller must have independently reviewed the exact excerpt for remote use.
    external: bool = False

    def check(self):
        if type(self.pos) is not int or not 1 <= self.pos <= 2**62:
            raise ValueError("invalid source position")
        if self.turn is not None:
            label(self.turn)
        if self.phase not in ("user", "commentary", "final") or not safe_text(self.body, phase=self.phase):
            raise Denied("unapproved or missing visible text")
        if type(self.external) is not bool or (self.external and not exportable(self.body, phase=self.phase)):
            raise Denied("not eligible for remote use")
        if self.stamp is not None and (
            not isinstance(self.stamp, str) or len(self.stamp) > 48
            or not re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", self.stamp)
            or datetime.fromisoformat(self.stamp).tzinfo is None
        ):
            raise ValueError("timestamp requires timezone or null")


def placeholders(values):
    return ",".join("?" for _ in values)


class Store:
    """One WAL owner per profile. Serialize short transactions, never model calls."""

    def __init__(self, home, *, segment_chars=4096, segment_idle=900, clock=time.time, automatic=False):
        self.automatic = automatic
        self.lock = threading.RLock()
        self.on_invalidate = None
        self.clock = clock
        self.segment_chars = segment_chars
        self.segment_idle = segment_idle
        if segment_chars < 1 or segment_idle <= 0:
            raise ValueError("invalid segment limits")
        root = Path(home)
        root.mkdir(exist_ok=True, parents=True)
        path = root / "codex-v2.sqlite3"
        self.readonly = path.resolve().as_uri()+"?mode=ro"
        self.db = sqlite3.connect(path, timeout=2, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3):
            self.db.close()
            raise ValueError("unsupported database version")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA secure_delete=ON")
        if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            self.db.close()
            raise OSError("WAL unavailable")
        self.db.execute("PRAGMA synchronous=FULL")
        if version < 3:
            schema = Path(__file__).with_name("tables.sql").read_text("utf-8")
            if version == 1:
                schema = "ALTER TABLE projects ADD COLUMN record_epoch INTEGER NOT NULL DEFAULT 1;\n" + schema
            if version:
                schema += ("\nINSERT OR IGNORE INTO prompt_receipts(sid,nonce) "
                           "SELECT sid,nonce FROM sessions WHERE nonce IS NOT NULL;")
            try:
                self.db.executescript("BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;")
            except sqlite3.Error:
                self.db.close()
                raise

        if automatic:
            self.db.execute("""CREATE TABLE IF NOT EXISTS cue_vectors(
                event INTEGER, term TEXT, model TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(event,term),
                FOREIGN KEY(event,term) REFERENCES cues(event,term) ON DELETE CASCADE
                ) WITHOUT ROWID""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS approvals(
                mid TEXT REFERENCES messages(mid) ON DELETE CASCADE, purpose TEXT, digest TEXT,
                PRIMARY KEY(mid,purpose)) WITHOUT ROWID""")

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def write(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def policy(self, project):
        with self.lock:
            row = self.db.execute("SELECT * FROM projects WHERE project=?", (label(project),)).fetchone()
            if not row:
                raise Denied("unknown project")
            return dict(row)

    def _invalidate(self, project):
        if self.on_invalidate:
            self.on_invalidate(project)
        self.db.execute("UPDATE projects SET epoch=epoch+1 WHERE project=?", (project,))
        self.db.execute("""UPDATE sessions SET generation=generation+1,mode='off'
                           WHERE project=?""", (project,))
        self.db.execute("DELETE FROM active WHERE sid IN (SELECT sid FROM sessions WHERE project=?)",
                        (project,))

    def configure(self, project, *, record=False, recall=False, embedding=False, remote=False):
        """Replace the complete grant. Absence of a permission means denial."""
        flags = record, recall, embedding, remote
        if not all(type(flag) is bool for flag in flags):
            raise ValueError("permissions must be boolean")
        with self.write() as db:
            old = db.execute("SELECT record,recall,embedding,remote FROM projects WHERE project=?",
                             (label(project),)).fetchone()
            if old and tuple(old) == flags:
                return
            db.execute("""INSERT INTO projects(project,record,recall,embedding,remote)
                VALUES (?,?,?,?,?) ON CONFLICT(project) DO UPDATE SET record=excluded.record,
                record_epoch=projects.record_epoch+(projects.record<>excluded.record),
                recall=excluded.recall,embedding=excluded.embedding,remote=excluded.remote""",
                       (project, *flags))
            if old:
                self._invalidate(project)
                for dst, in db.execute("SELECT dst FROM shares WHERE src=?", (project,)).fetchall():
                    self._invalidate(dst)

    def share(self, src, dst, enabled):
        if type(enabled) is not bool or src == dst:
            raise ValueError("invalid share")
        with self.write() as db:
            self.policy(src)
            self.policy(dst)
            sql = ("INSERT OR IGNORE INTO shares VALUES(?,?)" if enabled else
                   "DELETE FROM shares WHERE src=? AND dst=?")
            if db.execute(sql, (src, dst)).rowcount:
                self._invalidate(dst)

    def sources(self, project, mode="all"):
        with self.lock:
            if mode not in ("all", "local") or not self.policy(project)["recall"]:
                return []
            rows = self.db.execute("""SELECT src FROM shares JOIN projects ON src=project
                WHERE dst=? AND recall ORDER BY src""", (project,)) if mode == "all" else []
            return [project, *(r[0] for r in rows)]

    def session(self, project, sid, *, create=False):
        with self.lock:
            if create:
                self.policy(project)
                self.db.execute("INSERT OR IGNORE INTO sessions(sid,project) VALUES(?,?)",
                                (label(sid), project))
            row = self.db.execute("SELECT * FROM sessions WHERE sid=? AND project=?",
                                  (label(sid), label(project))).fetchone()
            if row is None:
                raise Denied("missing or conflicting session binding")
            return dict(row)

    def _writable(self, project, sid):
        if not self.policy(project)["record"]:
            raise Denied("recording disabled")
        self.session(project, sid, create=True)

    def gap(self, project, sid, pos):
        if type(pos) is not int or not 1 <= pos <= 2**62:
            raise ValueError("invalid gap")
        with self.write() as db:
            self._writable(project, sid)
            db.execute("""INSERT OR IGNORE INTO gaps SELECT ?,? WHERE NOT EXISTS
                (SELECT 1 FROM messages WHERE sid=? AND pos=?)""", (sid, pos, sid, pos))

    def append(self, project, sid, msg):
        return self.append_many(project, sid, [msg])[0]

    def append_many(self, project, sid, messages):
        if not messages or len(messages) > 512 or any(not isinstance(m, Message) for m in messages):
            raise ValueError("visible messages required")
        for m in messages:
            m.check()
        with self.write():
            self._writable(project, sid)
            return [self._append(project, sid, m) for m in messages]

    def _append(self, project, sid, msg):
        db = self.db
        mid = source_id(project, sid, msg.pos)
        if db.execute("SELECT 1 FROM removed WHERE mid=?", (mid,)).fetchone():
            raise Denied("deleted source")
        existing = db.execute("SELECT turn,phase,body,stamp,external FROM messages WHERE mid=?",
                              (mid,)).fetchone()
        payload = msg.turn, msg.phase, msg.body, msg.stamp, msg.external
        if existing:
            if tuple(existing) != payload:
                # Prompt hooks precede the completed item. Only its missing time can change.
                if (msg.phase == "user" and msg.turn and msg.stamp and not msg.external
                        and tuple(existing) == (msg.turn,"user",msg.body,None,False)):
                    db.execute("UPDATE messages SET stamp=? WHERE mid=?", (msg.stamp,mid))
                else:
                    raise Conflict("source already bound to another message")
            return mid
        now = self.clock()
        previous = db.execute("""SELECT last_pos FROM segments WHERE sid=?
                                 ORDER BY first_pos DESC LIMIT 1""", (sid,)).fetchone()
        if previous and msg.pos <= previous[0]:
            raise Conflict("out-of-order source submission")
        first_missing = previous[0]+1 if previous else 1
        if msg.pos > first_missing:
            # Mark both edges without allocating one row per unknown position.
            db.executemany("INSERT OR IGNORE INTO gaps VALUES(?,?)",
                           [(sid,first_missing),(sid,msg.pos-1)])
        section = db.execute("SELECT * FROM segments WHERE sid=? AND cause IS NULL", (sid,)).fetchone()
        if section and now - section["touched"] >= self.segment_idle:
            self._finish(sid, "idle")
            section = None
        n = len(msg.body)
        if section and section["size"] + n > self.segment_chars:
            # A single large original stays whole, without absorbing its predecessor.
            self._finish(sid, "length")
            section = None
        if section:
            seg = section["seg"]
            n += section["size"]
            db.execute("UPDATE segments SET last_pos=?,size=?,touched=? WHERE seg=?",
                       (msg.pos, n, now, seg))
        else:
            seg = db.execute("""INSERT INTO segments(sid,first_pos,last_pos,size,touched)
                VALUES(?,?,?,?,?)""", (sid, msg.pos, msg.pos, n, now)).lastrowid
        rid = db.execute("""INSERT INTO messages(mid,project,sid,pos,turn,phase,body,stamp,external,seg)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (mid, project, sid, msg.pos, *payload, seg)).lastrowid
        if self.automatic and msg.external:
            from .approval import allowed, digest, reply_allowed
            policy = self.policy(project)
            if msg.phase != "user" and not reply_allowed(self, project, sid, msg.pos, msg.turn):
                raise Denied("missing approved user turn")
            for purpose in ("graph", "candidate"):
                if not (policy["remote"] and policy["recall"] and msg.turn
                        and msg.stamp and allowed(msg.body, purpose, phase=msg.phase)):
                    raise Denied("unapproved source")
                proof = digest(project, sid, msg.turn, msg.pos, msg.phase, msg.stamp, msg.body,
                               policy["epoch"], purpose)
                db.execute("INSERT INTO approvals VALUES(?,?,?)", (mid, purpose, proof))
        db.execute("DELETE FROM gaps WHERE sid=? AND pos=?", (sid, msg.pos))
        db.executemany("INSERT INTO terms VALUES(?,?,?)",
                       ((project, word, rid) for word in terms(msg.body)))
        if n >= self.segment_chars:
            self._finish(sid, "length")
        return mid

    def _finish(self, sid, cause):
        return self.db.execute("UPDATE segments SET cause=? WHERE sid=? AND cause IS NULL",
                               (cause, sid)).rowcount

    def finish(self, project, sid, cause):
        if cause not in ("end", "compact"):
            raise ValueError("invalid boundary")
        with self.write():
            self.session(project, sid)
            return self._finish(sid, cause)

    def expire(self):
        with self.write() as db:
            return db.execute("""UPDATE segments SET cause='idle'
                WHERE cause IS NULL AND touched<=?""", (self.clock() - self.segment_idle,)).rowcount

    def lexical(self, project, text, limit=12, *, mode="all", exclude=None):
        with self.lock:
            scope = self.sources(project, mode)
            if not scope or not safe_text(text):
                return {}
            return literal(self.db, scope, text, limit, exclude)

    def get(self, project, mid, *, mode="all"):
        with self.lock:
            scope = self.sources(project, mode)
            if scope:
                row = self.db.execute(f"""SELECT * FROM messages WHERE mid=? AND
                    project IN ({placeholders(scope)})""", (mid, *scope)).fetchone()
                if row:
                    return dict(row)
            return None

    def neighbor(self, project, mid, direction, *, mode="all"):
        if direction not in (-1, 1):
            raise ValueError("invalid direction")
        with self.lock:
            row = self.get(project, mid, mode=mode)
            if not row:
                return None
            pos = row["pos"] + direction
            found = self.db.execute("SELECT * FROM messages WHERE sid=? AND pos=?",
                                    (row["sid"], pos)).fetchone()
            return dict(found) if found else None

    def delete(self, project, mid):
        """Owner action. Tombstone the location, discard even cross-section context."""
        with self.write() as db:
            self.policy(project)
            row = db.execute("SELECT sid,seg,pos FROM messages WHERE mid=? AND project=?",
                             (mid, project)).fetchone()
            if row is None:
                raise Denied("source unavailable")
            sections = {row["seg"]}
            sections.update(r[0] for r in db.execute(
                "SELECT seg FROM events JOIN links USING(event) WHERE mid=?", (mid,)))
            nxt = db.execute("SELECT min(seg) FROM segments WHERE sid=? AND seg>?",
                             (row["sid"], row["seg"])).fetchone()[0]
            if nxt:
                sections.add(nxt)
            for seg in sections:
                db.execute("DELETE FROM events WHERE seg=?", (seg,))
                db.execute("UPDATE segments SET revision=revision+1,ready=0,prompt=NULL WHERE seg=?",
                           (seg,))
            db.execute("INSERT INTO removed VALUES(?)", (mid,))
            # The origin cascades via FK. Also purge events referencing this
            # fixed-width message ID as a candidate, hop or delivered source.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recall_samples'").fetchone():
                db.execute("DELETE FROM recall_samples WHERE instr(data,?)>0", (mid,))
            db.execute("DELETE FROM messages WHERE mid=?", (mid,))
            db.execute("INSERT OR IGNORE INTO gaps VALUES(?,?)",(row["sid"],row["pos"]))
            self._invalidate(project)
            for dst, in db.execute("SELECT dst FROM shares WHERE src=?", (project,)).fetchall():
                self._invalidate(dst)
        with self.lock:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
