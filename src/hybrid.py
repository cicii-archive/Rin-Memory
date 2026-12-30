"""Opt-in local dense candidates. Index writes never hold a lock during inference."""
from itertools import chain, islice
import math
import struct

import archive
import local_embed
import reader
from privacy import PRIVATE, SECRET, VETO

VECTOR = struct.Struct('<1024f')
MIN_SCORE = 0.55  # provisional for short BGE-M3 messages, not a probability
SOURCES = {'message': ('messages','m3_messages'), 'raw': ('raw_lines','m3_raw')}


def allowed(text):
    return (text and text.strip() and len(text)<=4096 and '\x00' not in text
            and not any(rule.search(text) for rule in (SECRET, PRIVATE, VETO)))


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def unseen_rows(rows,seen):
    return (r for r in rows if (r['sid'],r['n']) not in seen)


def schema(db, table, idx):
    db.execute(f"""CREATE TABLE IF NOT EXISTS {idx}(
        sid TEXT, n INTEGER, model TEXT NOT NULL, vec BLOB NOT NULL,
        PRIMARY KEY(sid,n), FOREIGN KEY(sid,n) REFERENCES {table} ON DELETE CASCADE)""")
    fields = 'body,state' if table=='raw_lines' else 'body'
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_{idx}
        AFTER UPDATE OF {fields} ON {table} BEGIN
        DELETE FROM {idx} WHERE sid=OLD.sid AND n=OLD.n; END""")


def build(root, source, sid):
    table,idx = SOURCES[source]
    visible = " AND state='已存'" if source=='raw' else ''
    last = written = reused = skipped = 0
    revision = None
    while True:
        with archive.connect(root) as db:
            if not exists(db,table):
                break
            rows = db.execute(f"""SELECT n,body FROM {table} WHERE sid=? AND n>?
                {visible} ORDER BY n LIMIT 16""",(sid,last)).fetchall()
            if not rows:
                break
            cached = {}
            if exists(db,idx):
                cached = dict(db.execute(f"""SELECT n,model FROM {idx}
                    WHERE sid=? AND n>? AND n<=? AND length(vec)=?""",
                    (sid,last,rows[-1]['n'],VECTOR.size)))
        last = rows[-1]['n']
        batch = [(n,b) for n,b in rows if allowed(b)]
        skipped += len(rows)-len(batch)
        if not batch:
            continue
        try:
            revision = revision or local_embed.model_id()
            todo = [(n,b) for n,b in batch if cached.get(n)!=revision]
            reused += len(batch)-len(todo)
            if not todo:
                continue
            vectors = local_embed.embed([b for n,b in todo],timeout=90)
            if local_embed.model_id()!=revision:
                raise local_embed.Unavailable
        except local_embed.Unavailable:
            raise ValueError(f'本机 BGE-M3 不可用或版本变化，已写 {written} 条，可重试') from None
        with archive.connect(root,True,existing=True) as db:
            schema(db,table,idx)
            for (n,body),vec in zip(todo,vectors,strict=True):
                # Deletion, suppression or edits during inference invalidate this batch row.
                changed = db.execute(f"""INSERT OR REPLACE INTO {idx}(sid,n,model,vec)
                    SELECT sid,n,?,? FROM {table} WHERE sid=? AND n=? AND body=? {visible}""",
                    (revision,VECTOR.pack(*vec),sid,n,body)).rowcount
                written += changed
                skipped += 1-changed
    return f'BGE-M3 · {source} {sid} · 写入 {written} · 复用 {reused} · 跳过 {skipped}'


def prepare(root, source, sid, phrase, intent, dt, seen):
    """Resolve the query before the CLI starts its read transaction."""
    q = intent or phrase
    if not allowed(q):
        return '仅字面·查询未编码\n'
    idx = SOURCES[source][1]
    sql = f'SELECT 1 FROM {idx} WHERE (? IS NULL OR sid=?)'
    args = (sid,sid)
    with archive.connect(root) as db:
        if not exists(db,idx) or not db.execute(sql,args).fetchone():
            return '仅字面·无索引\n'
        matches = reader.literal_messages(db,phrase,sid,dt,raw=source=='raw')
        if len(list(islice(unseen_rows(matches,seen),2)))==2:
            return None
    try:
        revision = local_embed.model_id()
        with archive.connect(root) as db:
            if not db.execute(sql+' AND model=?',(*args,revision)).fetchone():
                return '仅字面·版本不符\n'
        vector, = local_embed.embed([q])
        if local_embed.model_id()!=revision:
            raise local_embed.Unavailable
        return revision,vector
    except local_embed.Unavailable:
        return '仅字面·模型不可用\n'


def merge(db, exact, q, source, sid, dt, seen, prepared):
    if isinstance(prepared,str):
        return exact,prepared
    # Recheck the page in case messages arrived during inference.
    literals = list(islice(unseen_rows(exact,seen),2))
    if len(literals)==2:
        return chain(literals,exact),''
    revision,vector = prepared
    table,idx = SOURCES[source]
    join = '' if source=='raw' else ' JOIN sessions s ON s.sid=m.sid'
    scope = "m.state='已存'" if source=='raw' else (
        '(:d IS NULL OR coalesce(substr(m.stamp,1,10),s.dt)=:d)')
    rows = db.execute(f"""SELECT m.sid,m.n,m.speaker,m.body,v.vec FROM {table} m
        JOIN {idx} v ON v.sid=m.sid AND v.n=m.n {join}
        WHERE v.model=:model AND (:sid IS NULL OR m.sid=:sid) AND {scope}
        AND m.body IS NOT NULL AND NOT instr(m.body,:q) ORDER BY m.sid,m.n""",
        dict(model=revision,sid=sid,d=dt,q=q))
    def candidates():
        for row in rows:
            if (row['sid'],row['n']) in seen or not allowed(row['body']):
                continue
            blob = row['vec']
            if not isinstance(blob,bytes) or len(blob)!=VECTOR.size:
                continue
            v = VECTOR.unpack(blob)
            if not math.isclose(math.hypot(*v),1,abs_tol=1e-5):
                continue
            score = sum(a*b for a,b in zip(v,vector))
            if score>=MIN_SCORE:
                yield score,row

    best = max(candidates(),key=lambda item:item[0],default=None)
    if best is None:
        return literals,''
    # At most one unverified suggestion per query. Use --seen to ask for another.
    return [*literals,best[1]],''
