"""Rebuildable vectors. The source table is the durable todo list."""
from array import array
from contextlib import closing
import sqlite3
import heapq
import math
from operator import mul
import threading
import time

from .deepseek import VERSION
from .ollama import Unavailable
from .sampling import ms
from .store import placeholders, safe_text


def _dot(a, b):
    return math.sumprod(a, b) if hasattr(math, "sumprod") else sum(map(mul, a, b))


def _unit(values):
    norm = math.hypot(*values)
    if not values or not math.isfinite(norm) or not norm:
        raise Unavailable("bad vector")
    return array("f", (x / norm for x in values))


def _plain(rows, vector, threshold):
    query = list(vector)
    for mid, raw, local in rows:
        if len(raw) != len(vector)*vector.itemsize:
            continue
        score = _dot(query, memoryview(raw).cast("f"))
        if threshold <= score <= 1.00001:
            yield score, local, mid


def _accelerated(rows, vector, threshold, np):
    """Batch the same dot products with double accumulation and no persistent cache."""
    q = np.asarray(vector, dtype=np.float64)
    for start in range(0,len(rows),512):
        block = [(mid,raw,local) for mid,raw,local in rows[start:start+512]
                 if len(raw)==len(vector)*vector.itemsize]
        if not block:
            continue
        raw = b"".join(r[1] for r in block)
        matrix = np.frombuffer(raw,dtype=np.float32).reshape(len(block),len(vector))
        with np.errstate(invalid="ignore"):
            scores = np.einsum("ij,j->i",matrix,q,dtype=np.float64,optimize=False)
        for score,(mid,_,local) in zip(scores.tolist(),block):
            if threshold <= score <= 1.00001:
                yield score, local, mid


def _scan(cursor, vector, threshold):
    # Avoid importing a numeric runtime into command hooks or tiny databases.
    rows = cursor.fetchmany(512)
    np = None
    if len(rows)==512:
        try:
            import numpy as np
        except ImportError:
            pass
    while rows:
        if np is None:
            yield from _plain(rows,vector,threshold)
        else:
            yield from _accelerated(rows,vector,threshold,np)
        rows = cursor.fetchmany(512)


class Matches(dict):
    """Keep raw scores and their order intact, including when only cues hit."""
    def __init__(self, raw, cues):
        super().__init__(raw)
        self.cues = cues


class VectorIndex:
    def __init__(self, store, client, threshold=0.60):
        self.store = store
        self.client = client
        self.threshold = threshold
        self.write_lock = threading.Lock()
        self.cursor = 0

    def fill(self):
        """One bounded batch. Never hold a transaction across inference."""
        with self.write_lock:
            s = self.store
            with s.lock:
                if not s.db.execute("SELECT 1 FROM projects WHERE embedding AND recall").fetchone():
                    return 0
            model = self.client.identity()
            with s.lock:
                query = """SELECT m.rid,m.mid,m.body,m.project,p.epoch FROM messages m
                  JOIN projects p USING(project) LEFT JOIN vectors v ON v.mid=m.mid
                  WHERE p.embedding AND p.recall AND m.rid>? AND (v.mid IS NULL OR v.model<>?)
                  ORDER BY m.rid LIMIT 16"""
                rows = s.db.execute(query, (self.cursor, model)).fetchall()
                if not rows and self.cursor:
                    self.cursor = 0
                    rows = s.db.execute(query, (0, model)).fetchall()
            if not rows:
                return self._fill_cues(model) if s.automatic else 0
            inputs, owners = [], []
            for row in rows:
                body = row["body"]
                for i in range(0, len(body), 4096):
                    inputs.append(body[i:i+4096])
                    owners.append(row["mid"])
            chunks = {}
            for i in range(0, len(inputs), 16):
                with s.lock:
                    if not self._valid(rows):
                        return 0
                batch = inputs[i:i+16]
                vecs = self.client.embed(batch)
                for mid, vec in zip(owners[i:i+16], vecs, strict=True):
                    chunks.setdefault(mid, []).append(vec)
            if self.client.identity() != model:
                raise Unavailable("model changed")
            records = [(mid, model, _unit([sum(x) for x in zip(*parts, strict=True)]).tobytes())
                       for mid, parts in chunks.items()]
            with s.write() as db:
                if not self._valid(rows):
                    return 0
                db.executemany("""INSERT INTO vectors(mid,model,data) VALUES(?,?,?)
                    ON CONFLICT(mid) DO UPDATE SET model=excluded.model,data=excluded.data""", records)
            self.cursor = rows[-1]["rid"]
            return len(rows)

    def _fill_cues(self, model):
        s = self.store
        query = """SELECT c.event,c.term,c.original,g.revision,p.epoch
            FROM cues c JOIN events e USING(event) JOIN segments g USING(seg)
            JOIN sessions u USING(sid) JOIN projects p USING(project)
            LEFT JOIN cue_vectors v USING(event,term)
            WHERE p.embedding AND p.recall AND g.ready AND g.prompt=?
            AND (v.model IS NULL OR v.model<>?) ORDER BY c.event,c.term LIMIT 16"""
        with s.lock:
            rows = s.db.execute(query, (VERSION, model)).fetchall()
        if not rows:
            return 0
        vectors = self.client.embed([r["original"] for r in rows])
        if self.client.identity() != model:
            raise Unavailable("model changed")
        records = [(r["event"], r["term"], model, _unit(v).tobytes())
                   for r, v in zip(rows, vectors, strict=True)]
        with s.write() as db:
            # A deletion, rebuild or policy change can invalidate a batch in flight.
            if rows != db.execute(query, (VERSION, model)).fetchall():
                return 0
            db.executemany("""INSERT INTO cue_vectors VALUES(?,?,?,?)
                ON CONFLICT(event,term) DO UPDATE SET model=excluded.model,data=excluded.data""",
                           records)
        return len(records)

    def _valid(self, rows):
        s = self.store
        return all(s.policy(r["project"])["epoch"] == r["epoch"] and
                   s.db.execute("SELECT 1 FROM messages WHERE mid=?", (r["mid"],)).fetchone()
                   for r in rows)

    def _cue_scores(self, db, scope, exclude, model, vector, raw, limit):
        rows = db.execute(f"""SELECT v.event,v.data,0 FROM cue_vectors v
            JOIN events e USING(event) JOIN segments g USING(seg) JOIN sessions u USING(sid)
            WHERE u.project IN ({placeholders(scope)}) AND u.sid IS NOT ?
            AND g.ready AND g.prompt=? AND v.model=?""", (*scope, exclude, VERSION, model))
        # Multiple matching cues or events must not give one source multiple votes.
        events = {}
        for score, _, event in _scan(rows, vector, self.threshold):
            events[event] = max(score, events.get(event, 0))
        scores = {}
        for event, score in events.items():
            for mid, in db.execute("SELECT mid FROM links WHERE event=?", (event,)):
                scores[mid] = max(score, scores.get(mid, 0))
        order = heapq.nlargest(limit, scores, key=lambda m: (scores[m], raw.get(m, 0), m))
        return {mid: scores[mid] for mid in order}

    def search(self, project, question, limit=12, *, mode="all", exclude=None, timeout=30.0):
        s = self.store
        started = time.monotonic()
        with s.lock:
            grant = s.policy(project)
            scope = [p for p in s.sources(project, mode) if s.policy(p)["embedding"]]
            if not grant["embedding"] or not scope or not safe_text(question):
                return {}
        model = self.client.identity(timeout=min(timeout, 2))
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise Unavailable("deadline")
        embed_start = time.monotonic()
        vector = _unit(self.client.embed([question[-4096:]], timeout=remaining)[0])
        embed_ms = ms(embed_start)
        if model != self.client.identity(timeout=min(timeout, 2)):
            raise Unavailable("model changed")
        # Snapshot only the already-authorised projects. Keep model work and
        # the scan off the writer connection, then re-check before returning.
        try:
            with closing(sqlite3.connect(s.readonly,uri=True,timeout=2)) as db:
                db.execute("PRAGMA mmap_size=134217728")
                db.execute("BEGIN")
                current = db.execute("SELECT epoch FROM projects WHERE project=?",(project,)).fetchone()
                if not current or current[0] != grant["epoch"]:
                    return {}
                scan_start = time.monotonic()
                rows = db.execute(f"""SELECT m.mid,v.data,m.project=? FROM messages m
                    JOIN vectors v ON m.mid=v.mid WHERE m.project IN ({placeholders(scope)})
                    AND m.sid IS NOT ? AND v.model=?""", (project, *scope, exclude, model))
                top = heapq.nlargest(limit,_scan(rows,vector,self.threshold))
                raw = {mid: score for score, _, mid in top}
                if s.automatic:
                    raw_ms = ms(scan_start)
                    cue_start = time.monotonic()
                    raw = Matches(raw, self._cue_scores(db, scope, exclude, model, vector, raw, limit))
                    raw.timings = dict(embed_ms=embed_ms, raw_ms=raw_ms, cue_ms=ms(cue_start))
        except sqlite3.Error as error:
            raise Unavailable("vector snapshot unavailable") from error
        with s.lock:
            if s.policy(project)["epoch"] != grant["epoch"]:
                return {}
            return raw
