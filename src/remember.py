"""Store a deliberately selected conversation excerpt and its diary entry."""
from hashlib import sha256
import json

import archive
from privacy import check_privacy
from sources import day, mid


def _text(s):
    if not isinstance(s, str) or not s.strip() or '\x00' in s:
        raise ValueError('标题、感想和每条原话均须是非空文本')
    return s.replace('\r\n', '\n').replace('\r', '\n')


def _validate(data, confirmed):
    if not isinstance(data, dict) or set(data) != {'privacy','date','title','body','messages'}:
        raise ValueError('需要 privacy、date、title、body 和 messages 五个字段')
    if data['date'] is not None and not isinstance(data['date'], str):
        raise ValueError('日期须为 YYYY-MM-DD，未知用 null')
    dt = day(data['date'])
    title, body = _text(data['title']), _text(data['body'])
    messages = data['messages']
    if not isinstance(messages, list) or not messages:
        raise ValueError('缺少可核实的原话，未保存')
    selected = []
    for item in messages:
        if not isinstance(item, list) or len(item)!=2 or item[0] not in (
                '用户','Rin','用户（节选）','Rin（节选）'):
            raise ValueError('每条消息需标明用户或 Rin，部分引用加（节选）')
        selected.append([item[0], _text(item[1])])
    text = '\n'.join([title, body, *(m[1] for m in selected)])
    check_privacy(data['privacy'],text,confirmed)
    return dt, title, body, selected


def remember(root, data, confirmed=False):
    dt, title, body, rows = _validate(data, confirmed)
    # Exclude commentary from identity so retries cannot replace an edited entry.
    raw = json.dumps({'date':dt, 'messages':rows},ensure_ascii=False,
                     separators=(',',':')).encode('utf-8')
    digest = sha256(raw).hexdigest()
    sid, key = 'S'+digest[:12], 'D'+digest[:12]
    ref = f'{sid} / M01–{mid(len(rows))}'
    with archive.connect(root,write=True,existing=True) as db:
        old = db.execute('SELECT sid FROM sessions WHERE digest=?',(digest,)).fetchone()
        if old:
            if archive.raw_path(root,digest).read_bytes()!=raw:
                raise ValueError('原件校验失败，未写入')
            note = db.execute('SELECT id FROM notes WHERE sid=? ORDER BY rowid LIMIT 1',
                              (old[0],)).fetchone()
            return (f'已记录 {note[0]} · {old[0]}，未重复写入' if note else
                    f'节选 {old[0]} 已存在，未重建日记')
        db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?)',
                   (sid,'对话节选 · '+sid,dt,digest,sid+'.json',len(rows)))
        db.executemany('INSERT INTO messages VALUES(?,?,?,?,NULL)',
                       ((sid,i,who,text) for i,(who,text) in enumerate(rows,1)))
        archive.save_note(db,key,title,dt,body,sid,1,len(rows))
        archive.store_original(root,digest,raw)
    return f'已记下 {key} · {ref}'
