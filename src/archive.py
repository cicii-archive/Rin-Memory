"""Local storage. All writers use BEGIN IMMEDIATE, including snapshot creation."""
from contextlib import contextmanager, closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import tempfile
import zipfile

from sources import parse, day, mid, gaps

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
 sid TEXT PRIMARY KEY, title TEXT, dt TEXT, digest TEXT UNIQUE, filename TEXT, through INTEGER);
CREATE TABLE IF NOT EXISTS messages(
 sid TEXT REFERENCES sessions ON DELETE CASCADE, n INTEGER, speaker TEXT, body TEXT, stamp TEXT,
 PRIMARY KEY(sid,n));
CREATE TABLE IF NOT EXISTS notes(
 id TEXT PRIMARY KEY, title TEXT, dt TEXT, body TEXT, sid TEXT, lo INTEGER, hi INTEGER);
CREATE TABLE IF NOT EXISTS events(
 id TEXT PRIMARY KEY, sid TEXT, n INTEGER, winner TEXT, active INTEGER DEFAULT 1,
 FOREIGN KEY(sid,n) REFERENCES messages ON DELETE CASCADE);
CREATE UNIQUE INDEX IF NOT EXISTS counted ON events(sid,n) WHERE active=1;
"""


def ident(s):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,32}', s):
        raise ValueError("编号限 1–32 位英文、数字、下划线、短横线")
    return s


def raw_path(root, digest):
    if not re.fullmatch('[a-f0-9]{64}',digest):
        raise ValueError("原件校验码异常")
    return root / 'originals' / digest


@contextmanager
def connect(root, write=False, *, existing=False):
    path = root / 'rin.sqlite'
    if not path.is_file() and (existing or not write):
        raise ValueError('未找到档案库')
    if write and not existing:
        (root/'originals').mkdir(parents=True, exist_ok=True)
    target = path.resolve().as_uri()+'?mode=rw' if existing else path
    with closing(sqlite3.connect(target, timeout=10, uri=existing)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA secure_delete=ON')
        if write and not existing:
            db.executescript(SCHEMA)
        with db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db


def ingest(db, root, sid, file, title=None, dt=None, through=None, document=False):
    ident(sid)
    if file.suffix.lower() not in ('.md','.markdown','.txt','.html','.htm'):
        raise ValueError("只接受 Markdown、TXT、HTML")
    data = file.read_bytes()
    key = sha256(data).hexdigest()
    old = db.execute('SELECT * FROM sessions WHERE digest=? OR sid=? ORDER BY sid=? DESC',
                     (key,sid,sid)).fetchone()
    if old:
        if old['digest'] != key:
            raise ValueError("会话号已占用，禁止覆盖原件")
        if raw_path(root,key).read_bytes() != data:
            raise ValueError("存档损坏，请用备份恢复")
        return '已导入 '+old['sid']+'，未新增'
    rows = parse(data, file.suffix, document)
    end = rows[-1][0]
    if through is not None and through < end:
        raise ValueError("预期末号小于已导入消息号")
    db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?)',
               (sid, title or file.stem, day(dt), key, file.name, through or end))
    db.executemany('INSERT INTO messages VALUES(?,?,?,?,?)', ((sid,*r) for r in rows))
    store_original(root,key,data)
    missing = list(gaps([r[0] for r in rows], through or end))
    return f"{sid} · {len(rows)} 条" + (" · 缺 "+'、'.join(missing[:4])+(" 等" if len(missing)>4 else "") if missing else "")


def store_original(root, key, data):
    original = raw_path(root,key)
    if original.exists():
        if original.read_bytes() != data:
            raise ValueError("原件校验失败")
        return
    with tempfile.TemporaryDirectory(dir=original.parent) as folder:
        tmp = Path(folder)/'record'
        tmp.write_bytes(data)
        tmp.replace(original)


def pending(db, sid, lo, hi):
    if not sid:
        return True
    count = db.execute('SELECT count(*) FROM messages WHERE sid=? AND n BETWEEN ? AND ?',
                       (sid,lo,hi)).fetchone()[0]
    return count != hi-lo+1


def save_note(db, key, title, dt, body, sid=None, lo=None, hi=None, revise=False):
    ident(key)
    if not title.strip() or not body.strip():
        raise ValueError("标题和感想不能为空")
    if sid is not None:
        ident(sid)
        if not lo or not hi or hi < lo:
            raise ValueError("请指定有效来源区间")
    exists = db.execute('SELECT 1 FROM notes WHERE id=?',(key,)).fetchone()
    if bool(exists) != revise:
        raise ValueError('修订需要已有日记，覆盖请明确指定 --revise')
    db.execute('INSERT OR REPLACE INTO notes VALUES(?,?,?,?,?,?,?)',
               (key,title,day(dt),body,sid,lo,hi))
    return key + (' · 原文待补' if pending(db,sid,lo,hi) else ' · 已关联')


def message(db, sid, n):
    return db.execute('SELECT * FROM messages WHERE sid=? AND n=?',(sid,n)).fetchone()


def concede(db, key, sid, n, confirm):
    ident(key)
    ident(sid)
    if not confirm:
        raise ValueError('请人工核实本人明确认输且非玩笑，再加 --confirm')
    old = db.execute('SELECT * FROM events WHERE id=?',(key,)).fetchone()
    if old:
        if (sid,n) != (old['sid'],old['n']):
            raise ValueError('事件编号冲突')
        return '事件已处理' if old['active'] else '事件已撤销，未重计'
    row = message(db,sid,n)
    if not row:
        raise ValueError('未找到来源')
    # Restrict this first version to unambiguous endings and known participants.
    winner = {'用户':'Rin','使用者':'Rin','user':'Rin',
              'rin':'用户','assistant':'用户','助手':'用户'}.get(row['speaker'].lower())
    body = row['body'].strip()
    if (not winner or re.search(r'玩笑|逗你|假如|如果|才怪|假装|开玩|[?？“「]',body)
        or not re.search(r'(?:^|[，,。！!….\s])(?:这局)?(?:我认输|我输了|算你赢|我服输)了?[。！!…\.]*$',body)):
        raise ValueError('未识别明确认输或发言人不明，不计分')
    if db.execute('SELECT 1 FROM events WHERE sid=? AND n=? AND active=1',(sid,n)).fetchone():
        return '此来源已计分'
    db.execute('INSERT INTO events VALUES(?,?,?,?,1)',(key,sid,n,winner))
    return f'{key} · {winner} +1 · {sid} / {mid(n)}'


def undo(db, key):
    changed = db.execute('UPDATE events SET active=0 WHERE id=? AND active=1',(key,)).rowcount
    return '已撤销' if changed else '未找到有效事件'


def remove(root, kind, key, confirmed):
    if not confirmed:
        raise ValueError('删除不可逆，核对编号后加 --confirm')
    with connect(root,True) as db:
        if kind == 'note':
            return '已删除日记' if db.execute('DELETE FROM notes WHERE id=?',(key,)).rowcount else '未找到'
        row = db.execute('SELECT digest FROM sessions WHERE sid=?',(key,)).fetchone()
        if not row:
            return '未找到'
        path = raw_path(root,row[0])
        db.execute('DELETE FROM notes WHERE sid=?',(key,))
        db.execute('DELETE FROM sessions WHERE sid=?',(key,))
        db.commit()
        # Recheck under a fresh lock in case another writer reimported the source.
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM sessions WHERE digest=?',(row[0],)).fetchone():
            path.unlink(missing_ok=True)
    return '已删除会话、关联日记、事件与原件。请另行清理导出及旧备份。'


def _check_archive(db):
    required = {
        'sessions': 'sid title dt digest filename through'.split(),
        'messages': 'sid n speaker body stamp'.split(),
        'notes': 'id title dt body sid lo hi'.split(),
        'events': 'id sid n winner active'.split(),
    }
    tables = {r[0].lower() for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for name, cols in required.items():
        have = {r[1].lower() for r in db.execute(f'PRAGMA table_info({name})')}
        if name not in tables or not set(cols) <= have:
            raise ValueError(f'档案库结构异常，请检查 {name} 表')


def backup(root, target):
    if target.exists():
        raise ValueError('备份目标已存在')
    with connect(root,True,existing=True) as db, tempfile.TemporaryDirectory(dir=target.parent) as d:
        _check_archive(db)
        tmp = Path(d)
        # Keep writers locked while a separate read-only connection takes the snapshot.
        uri = (root/'rin.sqlite').resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri,uri=True,timeout=10)) as src, closing(sqlite3.connect(tmp/'rin.sqlite')) as dest:
            src.backup(dest)
        with zipfile.ZipFile(tmp/'snapshot.zip','w',zipfile.ZIP_DEFLATED) as z:
            z.write(tmp/'rin.sqlite','rin.sqlite')
            for key, in db.execute('SELECT digest FROM sessions'):
                try:
                    data = raw_path(root,key).read_bytes()
                except (OSError,TypeError) as exc:
                    raise ValueError('原件校验失败，备份中止') from exc
                if sha256(data).hexdigest()!=key:
                    raise ValueError("原件校验失败，备份中止")
                z.writestr('originals/'+key,data)
        (tmp/'snapshot.zip').rename(target)
    return '备份完成'


def restore(root, source):
    if root.exists():
        raise ValueError('请恢复到尚不存在的新目录')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as folder, zipfile.ZipFile(source) as z:
        tmp = Path(folder)/'restore'
        (tmp/'originals').mkdir(parents=True)
        (tmp/'rin.sqlite').write_bytes(z.read('rin.sqlite'))
        with connect(tmp) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError("备份数据库异常")
            for table in ('messages','notes','events'):
                db.execute(f'SELECT 1 FROM {table} LIMIT 1')
            for key, in db.execute('SELECT digest FROM sessions'):
                path = raw_path(tmp,key)
                data = z.read('originals/'+key)
                if sha256(data).hexdigest()!=key:
                    raise ValueError("备份原件校验失败")
                path.write_bytes(data)
        tmp.rename(root)
    return '已恢复至新目录'
