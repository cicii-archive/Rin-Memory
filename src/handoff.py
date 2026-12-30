"""Short, explicit work handoffs. Reading never consumes a record."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import archive
from reader import size, clip
from privacy import check_privacy


SCHEMA = """CREATE TABLE IF NOT EXISTS handoffs(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT UNIQUE NOT NULL,
    created TEXT NOT NULL,
    origin TEXT NOT NULL,
    topic TEXT NOT NULL,
    result TEXT NOT NULL,
    evidence TEXT NOT NULL,
    next_step TEXT NOT NULL,
    reply_to TEXT
)"""
EMPTY = '未找到工作交接'
ORIGINS = ('Work', 'Codex')
FIELDS = ('origin', 'topic', 'result', 'evidence', 'next')


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoffs'").fetchone()


def _validate(data, confirmed):
    if not isinstance(data, dict) or set(data) != {'privacy', *FIELDS}:
        raise ValueError('交接需要 privacy、origin、topic、result、evidence、next')
    values = []
    for field in FIELDS:
        text = data[field]
        if (not isinstance(text, str) or not text.strip()
                or any(ord(c) < 32 for c in text) or len(text.splitlines()) > 1):
            raise ValueError(f'{field} 需要单行非空文字')
        values.append(text.strip())
    if values[0] not in ORIGINS:
        raise ValueError('origin 只能是 Work 或 Codex')
    if size(values[1]) > 96 or size(''.join(values)) > 1150:
        raise ValueError('交接过长，请精简主题和摘要，不要粘贴整段对话')
    check_privacy(data['privacy'], '\n'.join(values), confirmed)
    return values


def save(root, data, confirmed=False, reply_to=None):
    values = _validate(data, confirmed)
    if reply_to is not None:
        archive.ident(reply_to)
    canonical = json.dumps([*values, reply_to], ensure_ascii=False).encode('utf-8')
    key = 'H' + sha256(canonical).hexdigest()[:16]
    # Creating the optional table is transactional, even on a pre-handoff archive.
    with archive.connect(root, write=True, existing=True) as db:
        db.execute('SELECT id FROM notes LIMIT 0')
        db.execute(SCHEMA)
        if db.execute('SELECT 1 FROM handoffs WHERE id=?', (key,)).fetchone():
            return f'已有交接 {key}，未重复写入'
        if reply_to:
            parent = db.execute('SELECT topic FROM handoffs WHERE id=?', (reply_to,)).fetchone()
            if not parent or parent[0] != values[1]:
                raise ValueError('请核对上一条交接编号和主题，未保存')
        stamp = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
        db.execute("""INSERT INTO handoffs
            (id,created,origin,topic,result,evidence,next_step,reply_to)
            VALUES(?,?,?,?,?,?,?,?)""", (key, stamp, *values, reply_to))
    return f'已交接 {key} · {values[0]} · {values[1]}'


def resume(db, budget, phrase='', origin=None, key=None, offset=0):
    if not _exists(db):
        return EMPTY
    rows = db.execute("""SELECT h.*,
            EXISTS(SELECT 1 FROM handoffs p WHERE p.id=h.reply_to AND p.topic=h.topic)
                AS parent_available,
            (SELECT id FROM handoffs WHERE topic=h.topic AND seq>h.seq
             ORDER BY seq DESC LIMIT 1) AS newer
        FROM handoffs h
        WHERE (:origin IS NULL OR origin=:origin)
          AND (:id IS NULL OR id=:id)
          AND (instr(topic,:q) OR instr(result,:q) OR instr(evidence,:q) OR instr(next_step,:q))
        ORDER BY seq DESC LIMIT 2 OFFSET :offset""",
        {'origin':origin, 'id':key, 'q':phrase, 'offset':offset}).fetchall()
    if not rows:
        return EMPTY
    r = rows[0]
    head = f"{r['id']} · {r['origin']} · {r['created']}"
    if r['reply_to']:
        head += f" · 接 {r['reply_to']}" if r['parent_available'] else " · 上一条交接不可用"
    if r['newer']:
        head += f" · 同主题有更新 {r['newer']}"
    body = (f"\n主题　{r['topic']}\n结果　{r['result']}\n依据　{r['evidence']}"
            f"\n下一步　{r['next_step']}")
    tail = f'\n更早 --offset {offset+1}' if len(rows)>1 else ''
    if size(head+body+tail) <= budget:
        return head+body+tail
    hint = f"\n仅预览 · 完整读取 --cap 1500 resume --id {r['id']}"
    return clip(head+body,budget-size(hint+tail)-3)+'…'+hint+tail


def remove(root, key, confirmed):
    if not confirmed:
        raise ValueError('删除不可逆，核对交接编号后加 --confirm')
    with archive.connect(root, write=True, existing=True) as db:
        if not _exists(db):
            return EMPTY
        n = db.execute('DELETE FROM handoffs WHERE id=?', (key,)).rowcount
        return '已删除工作交接，请另行清理旧备份' if n else EMPTY
