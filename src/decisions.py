"""Explicit, source-bound decisions. Never infer consent from a search hit."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import archive
from decision_rules import resolve
from privacy import check_privacy
from reader import clip, paginate, size
from sources import day, mid, number

ZONE = timezone(timedelta(hours=8))
TYPES = {'set':'原定','update':'更新','correct':'纠正','revoke':'撤销',
         'add':'补充','propose':'建议'}
STATES = {'active':'有效','first':'最初记录','unknown':'未确认',
          'revoked':'已撤销','conflict':'冲突待核','missing':'依据缺失'}
TABLES = {'message':'messages','raw':'raw_lines'}
UNKNOWN = '未找到已核实的约定'


def today():
    return datetime.now(ZONE).date().isoformat()


def digest(text):
    return sha256(text.encode('utf8')).hexdigest()


def exists(db,name='decisions'):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def schema(db,source):
    db.execute("""CREATE TABLE IF NOT EXISTS decisions(
        id TEXT PRIMARY KEY, topic_key TEXT NOT NULL, topic TEXT, kind TEXT NOT NULL,
        event TEXT NOT NULL, effective TEXT NOT NULL, recorded TEXT NOT NULL,
        parents TEXT NOT NULL, source TEXT, sid TEXT, n INTEGER,
        UNIQUE(topic_key,source,sid,n))""")
    db.execute('CREATE INDEX IF NOT EXISTS decision_ref ON decisions(source,sid,n)')
    table = TABLES[source]
    fields = ['sid','n','speaker','body'] + (['state'] if source=='raw' else [])
    change = ' OR '.join(f'NEW.{k} IS NOT OLD.{k}' for k in fields)
    # Keep a gap in the chain, or deleting a later decision could revive an old one.
    for op,when in [('DELETE',''),('UPDATE','WHEN '+change)]:
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS detach_{source}_{op}
            AFTER {op} ON {table} {when} BEGIN
            UPDATE decisions SET topic=NULL,source=NULL,sid=NULL,n=NULL
            WHERE source='{source}' AND sid=OLD.sid AND n=OLD.n; END""")


def evidence(db,source,sid,n):
    if source=='message':
        return archive.message(db,sid,n)
    if source=='raw' and exists(db,'raw_lines'):
        return db.execute("""SELECT speaker,body FROM raw_lines
            WHERE sid=? AND n=? AND state='已存' AND body IS NOT NULL""",(sid,n)).fetchone()


def label(text):
    if not isinstance(text,str) or not text.strip() or not text.isprintable() or size(text)>72:
        raise ValueError('主题须为非空单行，最多 72 字节')
    return text.strip()


def validate_links(db,topic_key,kind,parents,event,effective):
    if (not isinstance(parents,list) or not all(isinstance(k,str) for k in parents)
            or len(set(parents))!=len(parents)):
        raise ValueError('parents 须为无重复的标注编号列表')
    if kind in ('set','propose'):
        if parents:
            raise ValueError('原定和建议不带父记录')
        return
    if not parents or (kind=='add' and len(parents)!=1):
        raise ValueError('请指定被修改的记录，补充只能指向一条')
    for key in parents:
        r = db.execute('SELECT * FROM decisions WHERE topic_key=? AND id=?',
                       (topic_key,key)).fetchone()
        if not r or not r['source'] or r['kind'] in ('add','propose') or (
                kind=='add' and r['kind']=='revoke'):
            raise ValueError('请核对同主题的主记录及来源')
        if event<r['event'] or effective<r['effective']:
            raise ValueError('事件日与生效日不得早于对应父记录')


def mark(root,data,verified=False,confirmed=False):
    if not verified:
        raise ValueError('请先核实原话与标注关系，再加 --verified')
    if not isinstance(data,dict) or set(data)!={
            'topic','kind','source','event','effective','parents','privacy'}:
        raise ValueError('需要 topic、kind、source、event、effective、parents、privacy')
    topic = label(data['topic'])
    kind,parents = data['kind'],data['parents']
    if not isinstance(kind,str) or kind not in TYPES:
        raise ValueError('标注类型无效')
    if not isinstance(data['source'],str) or data['source'].count('/')!=2:
        raise ValueError('来源格式为 message/S01/M01 或 raw/S01/M01')
    source,sid,num = data['source'].split('/')
    archive.ident(sid)
    n = number(num)
    if not all(isinstance(data[k],str) and data[k] for k in ('event','effective')):
        raise ValueError('请提供事件与生效日期')
    event,effective = day(data['event']),day(data['effective'])
    if event>today():
        raise ValueError('未来安排请填写在生效日，事件日不能在未来')
    topic_key = digest(topic)
    with archive.connect(root,True,existing=True) as db:
        row = evidence(db,source,sid,n)
        if not row or not row['body'] or not row['body'].strip():
            raise ValueError('无可核实的原话')
        if kind!='propose' and (row['speaker'] or '').casefold() not in (
                '用户','使用者','用户（节选）','user'):
            raise ValueError('有效约定必须指向用户原话，建议用 propose')
        check_privacy(data['privacy'],topic+'\n'+row['body'],confirmed)
        schema(db,source)
        validate_links(db,topic_key,kind,parents,event,effective)
        refs = json.dumps(sorted(parents))
        identity = [topic_key,kind,event,effective,refs,source,sid,n]
        key = 'K'+digest(json.dumps(identity))[:16]
        old = db.execute('SELECT id,source FROM decisions WHERE id=?',(key,)).fetchone()
        if old:
            if old['source']:
                return f'已有标注 {key}'
            raise ValueError('原标注来源已失效，请核对')
        if db.execute('SELECT 1 FROM decisions WHERE topic_key=? AND source=? AND sid=? AND n=?',
                      (topic_key,source,sid,n)).fetchone():
            raise ValueError('此原话在本主题已有不同标注，未覆盖')
        stamp = datetime.now(ZONE).isoformat(timespec='seconds')
        db.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (key,topic_key,topic,kind,event,effective,stamp,refs,source,sid,n))
    return f'已标注 {key} · {TYPES[kind]}'


def load(db,topic_key,at):
    records = {}
    for r in db.execute("""SELECT * FROM decisions WHERE topic_key=? AND event<=?
                        ORDER BY event DESC,recorded DESC,rowid DESC""",(topic_key,at)):
        row = dict(r)
        row['parents'] = json.loads(row['parents'])
        original = evidence(db,r['source'],r['sid'],r['n'])
        row['available'] = bool(original and original['body'])
        records[r['id']] = row
    return records


def show(db,x,budget):
    if not exists(db):
        return UNKNOWN
    at = x.at or today()
    if x.id:
        r = db.execute('SELECT topic_key FROM decisions WHERE id=? AND event<=?',
                       (x.id,at)).fetchone()
        if not r:
            return UNKNOWN
        topic_key = r[0]
    else:
        topic_key = digest(label(x.topic))
    rows = load(db,topic_key,at)
    if not rows:
        return UNKNOWN
    state,keys = resolve(list(rows.values()),at,x.first)
    if x.history:
        keys = list(rows)
    topic = next((r['topic'] for r in rows.values() if r['available'] and r['topic']), '')
    title = ('历史' if x.history else STATES[state])+' · 截至'+at
    if topic:
        title += ' '+(topic if size(topic)<=24 else clip(topic,21)+'…')
    if not keys:
        return title+' · 请核对原文'
    if x.offset>=len(keys):
        return '未找到记录'
    def items():
        for key in keys:
            row = rows[key]
            if not row['available']:
                yield key+' ','来源已失效'
                continue
            source,sid,n = row['source'],row['sid'],row['n']
            original = evidence(db,source,sid,n)
            who = clip(' '.join((original['speaker'] or '未知').splitlines()),18)
            ref = f"{source}/{sid}/{mid(n)}"
            prefix = f"{TYPES[row['kind']]} {key} {ref} {who} "
            info = '' if row['kind']=='propose' else f"生效{row['effective']} "
            if x.history:
                links = ','.join(row['parents'])
                info = (f"事件{row['event']} "+info+f"标注{row['recorded']} "+
                        ('←'+links+' ' if links else ''))
            yield prefix,info+' '.join(original['body'].splitlines())
    return paginate(items(),budget,x.offset,3,title)


def badge(db,source,sid,lo,hi):
    """Annotate only the hit. Never substitute a different row for a filtered source."""
    if not exists(db):
        return '[未标注]'
    refs = db.execute("""SELECT id,topic_key FROM decisions WHERE source=? AND sid=?
                       AND n BETWEEN ? AND ? ORDER BY n,id LIMIT 2""",(source,sid,lo,hi)).fetchall()
    if not refs:
        return '[未标注]'
    key,topic_key = refs[0]
    if len(refs)>1:
        return '[多条待核 '+key+']'
    at = today()
    rows = load(db,topic_key,at)
    row = rows.get(key)
    if row and row['kind']=='propose':
        status = '建议'
    elif not row or row['effective']>at:
        status = '尚未生效'
    else:
        state,keys = resolve(list(rows.values()),at)
        status = STATES[state]
        if state=='active' and key not in keys:
            status = '旧版'
    return f'[{status} {key}]'
