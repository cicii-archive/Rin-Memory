"""Local fallback transcript. Never store an entire Codex rollout or tool payload."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import sys

import archive
import reader
from privacy import SECRET, VETO, needs_confirmation
from sources import mid, number

PROJECT = Path(__file__).resolve().parent
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS raw_threads(
    sid TEXT PRIMARY KEY, origin TEXT NOT NULL, source TEXT NOT NULL,
    pos INTEGER NOT NULL DEFAULT 0, boundary TEXT, UNIQUE(origin,source))""",
    """CREATE TABLE IF NOT EXISTS raw_lines(
    sid TEXT REFERENCES raw_threads ON DELETE CASCADE, n INTEGER, native TEXT, turn TEXT,
    stamp TEXT, speaker TEXT, phase TEXT, state TEXT, body TEXT, attachment INTEGER,
    PRIMARY KEY(sid,n), UNIQUE(sid,native))""",
    "CREATE INDEX IF NOT EXISTS raw_turn ON raw_lines(sid,turn,state)",
    """CREATE TABLE IF NOT EXISTS raw_pending(
    sid TEXT, n INTEGER, digest TEXT NOT NULL, PRIMARY KEY(sid,n),
    FOREIGN KEY(sid,n) REFERENCES raw_lines(sid,n) ON DELETE CASCADE)""",
    """CREATE TRIGGER IF NOT EXISTS raw_clear_pending AFTER UPDATE OF state ON raw_lines
    WHEN OLD.state='待确认' AND NEW.state!='待确认'
    BEGIN DELETE FROM raw_pending WHERE sid=OLD.sid AND n=OLD.n; END""",
    "CREATE TABLE IF NOT EXISTS raw_pauses(start TEXT PRIMARY KEY, stop TEXT)",
    "CREATE TABLE IF NOT EXISTS raw_skips(sid TEXT,turn TEXT,PRIMARY KEY(sid,turn))",
    """CREATE TABLE IF NOT EXISTS raw_receipts(
    sid TEXT REFERENCES raw_threads ON DELETE CASCADE, method TEXT, stamp TEXT,
    PRIMARY KEY(sid,method))""",
)


@dataclass(frozen=True)
class Line:
    native: str
    turn: str
    stamp: str | None
    speaker: str
    phase: str
    body: str
    attached: bool = False


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def receipt(db, sid, method):
    db.execute('INSERT OR REPLACE INTO raw_receipts VALUES(?,?,?)',(sid,method,utc()))


def tables(db):
    db.execute('SELECT id FROM notes LIMIT 0')
    for stmt in SCHEMA:
        db.execute(stmt)


def thread(db, origin, source):
    if not isinstance(source,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}',source):
        raise ValueError('需要固定会话号，只能使用字母、数字、短横线、下划线')
    sid = origin[0]+sha256((origin+'/'+source).encode()).hexdigest()[:16]
    db.execute('INSERT INTO raw_threads(sid,origin,source) VALUES(?,?,?) '
               'ON CONFLICT(origin,source) DO NOTHING',(sid,origin,source))
    return db.execute('SELECT * FROM raw_threads WHERE sid=?',(sid,)).fetchone()


def decision(db, sid, msg):
    if db.execute('SELECT 1 FROM raw_skips WHERE sid=? AND turn=?',(sid,msg.turn)).fetchone():
        return '跳过'
    if VETO.search(msg.body) and msg.speaker=='用户':
        return '跳过'
    if msg.stamp and db.execute(
            'SELECT 1 FROM raw_pauses WHERE start<=? AND (stop IS NULL OR stop>=?)',
            (msg.stamp,msg.stamp)).fetchone():
        return '跳过'
    if SECRET.search(msg.body):
        return '排除'
    if not msg.body.strip():
        return '无文本'
    if msg.turn:
        previous = {r[0] for r in db.execute(
            "SELECT state FROM raw_lines WHERE sid=? AND turn=? AND state!='已存'",(sid,msg.turn))}
        if '跳过' in previous:
            return '跳过'
        # A pending item has its own confirmation fingerprint. A credential
        # exclusion still guards later replies against accidental repetition.
        if '排除' in previous:
            return '待确认'
    if needs_confirmation(msg.body) or '\x00' in msg.body:
        return '待确认'
    return '已存'


def _version(sid, msg):
    fields = [sid,msg.native,msg.turn,msg.stamp,msg.speaker,msg.phase,msg.attached,msg.body]
    return sha256(json.dumps(fields,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def _confirm(db, sid, messages, n, prepare):
    old = db.execute("SELECT * FROM raw_lines WHERE sid=? AND n=? AND state='待确认'",
                     (sid,n)).fetchone()
    if not old:
        raise ValueError('目标并非该来源中可确认的待存位置，未写入')
    # A single-message operation must never ingest other lines or advance the cursor.
    matches = (m for m in messages if m.native==old['native'])
    msg = next(matches,None)
    if msg is None or any(other!=msg for other in matches):
        raise ValueError('未找到唯一的目标原文，未写入')
    if (old['speaker']!=msg.speaker or decision(db,sid,msg) in ('跳过','排除','无文本') or '\x00' in msg.body
            or (old['turn'],old['stamp'],old['phase'],old['attachment']) !=
               (msg.turn,msg.stamp,msg.phase,msg.attached)):
        raise ValueError('该内容不可保存或来源信息已变化')
    row = db.execute('SELECT digest FROM raw_pending WHERE sid=? AND n=?',(sid,n)).fetchone()
    version = _version(sid,msg)
    if not row:
        if not prepare:
            raise ValueError(f'旧位置无版本信息，先用 --prepare {sid}/{mid(n)} 绑定当前版本，再核对原文并重新征得同意')
        db.execute('INSERT INTO raw_pending VALUES(?,?,?)',(sid,n,version))
    elif row[0]!=version:
        raise ValueError(f'{sid}/{mid(n)} 待确认原文已变化，已回滚')
    if prepare:
        return f'{sid}/{mid(n)} 已绑定当前版本，目标正文未存。请核对来源并重新征得本条同意。'
    db.execute("UPDATE raw_lines SET state='已存',body=? WHERE sid=? AND n=?",
               (msg.body,sid,n))
    return f'{sid} · 新存 1 · 已确认 {mid(n)}'


def append(db, sid, messages, allow=None, *, prepare=False):
    if prepare and not allow:
        raise ValueError('请指定要核对的待确认位置')
    if allow is not None:
        prefix,_,n = allow.partition('/')
        if prefix!=sid:
            raise ValueError('须指定当前会话的完整编号，例如 SID/M03')
        return _confirm(db,sid,messages,number(n),prepare)
    last = db.execute('SELECT coalesce(max(n),0) FROM raw_lines WHERE sid=?',(sid,)).fetchone()[0]
    added = skipped = duplicate = 0
    for msg in messages:
        old = db.execute('SELECT * FROM raw_lines WHERE sid=? AND native=?',
                         (sid,msg.native)).fetchone()
        if old:
            if old['speaker']!=msg.speaker or (old['body'] is not None and old['body']!=msg.body):
                raise ValueError(f"{sid} / {mid(old['n'])} 原消息号内容冲突，已回滚")
            duplicate += 1
            continue
        state = decision(db,sid,msg)
        body = msg.body if state=='已存' else None
        last += 1
        db.execute('INSERT INTO raw_lines VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (sid,last,msg.native,msg.turn,msg.stamp,msg.speaker,msg.phase,state,body,msg.attached))
        if state=='待确认':
            db.execute('INSERT INTO raw_pending VALUES(?,?,?)',(sid,last,_version(sid,msg)))
        added += int(body is not None)
        skipped += int(body is None)
    return f'{sid} · 新存 {added} · 未存正文 {skipped} · 去重 {duplicate} · 共 {last} 个位置'


def codex_message(row, tid):
    if row.get('type')!='event_msg':
        return None
    event = row['payload']
    if event.get('type')!='item_completed' or event.get('thread_id')!=tid:
        return None
    item = event['item']
    kind = item.get('type')
    if kind not in ('UserMessage','AgentMessage'):
        return None
    user = kind=='UserMessage'
    phase = 'user' if user else item.get('phase')
    if phase not in ('user','final_answer','commentary') or (not user and phase=='user'):
        return None
    parts = item['content']
    texts = [p['text'] for p in parts if p.get('type') in ('text','Text')]
    body = ''.join(texts)
    attached = len(texts)!=len(parts)
    if user and body.lstrip().startswith('# Files mentioned by the user:') and '## My request:\n' in body:
        body = body.split('## My request:\n',1)[1]
        attached = True
    stamp = datetime.fromisoformat(row['timestamp'].replace('Z','+00:00'))
    if not stamp.tzinfo or not item.get('id') or not event.get('turn_id'):
        raise ValueError('无法核实消息编号或时间')
    return Line(item['id'],event['turn_id'],stamp.astimezone(timezone.utc).isoformat(timespec='microseconds'),
                '用户' if user else 'Rin',phase,body,attached)


def _boundary(f, pos):
    f.seek(max(0,pos-512))
    buf = f.read(min(pos,512))
    if f.tell()!=pos:
        raise ValueError('源文件长度变短，请复核')
    return sha256(buf).hexdigest()


def _resolved_path(path):
    """Use the same spelling for an existing local drive path and its extended form."""
    resolved = Path(path).resolve(strict=True)
    if os.name == 'nt' and re.match(r'^\\\\\?\\[a-zA-Z]:\\', str(resolved)):
        ordinary = Path(str(resolved)[4:])
        # Don't let Win32 trimming or a special device name redirect the comparison.
        if ordinary.samefile(resolved):
            return ordinary
    return resolved


def _sync(db, path, tid, project, allow=None, skip=False, *, prepare=False):
    with path.open('rb') as f:
        meta = json.loads(f.readline())
        p = meta['payload']
        if (meta.get('type')!='session_meta' or p.get('id')!=tid
                or not p.get('cwd') or _resolved_path(p['cwd'])!=_resolved_path(project)
                or isinstance(p.get('source'),dict) and 'subagent' in p['source']):
            raise ValueError('当前会话或项目根目录不匹配')
        info = thread(db,'Codex',tid)
        if skip:
            turn = None
            for line in f:
                if not line.endswith(b'\n'):
                    break
                r = json.loads(line)
                if r.get('type')=='event_msg' and r['payload'].get('type')=='task_started':
                    turn = r['payload'].get('turn_id')
            if not turn:
                raise ValueError('无法识别当前轮次')
            db.execute('INSERT OR IGNORE INTO raw_skips VALUES(?,?)',(info['sid'],turn))
            db.execute("UPDATE raw_lines SET state='跳过',body=NULL WHERE sid=? AND turn=?",
                       (info['sid'],turn))
            return '本轮不保存原文'
        if info['pos'] and _boundary(f,info['pos'])!=info['boundary']:
            raise ValueError('日志边界发生变化，停止追加，请核对源文件')
        if allow:
            f.seek(0)
            f.readline()
        pos = f.tell()
        def lines():
            nonlocal pos
            while line:=f.readline():
                if not line.endswith(b'\n'):
                    break
                pos = f.tell()
                msg = codex_message(json.loads(line),tid)
                if msg:
                    yield msg
        result = append(db,info['sid'],lines(),allow,prepare=prepare)
        if info['pos']>pos:
            raise ValueError('源文件缺失，未推进归档位置')
        if allow:
            return result
        db.execute('UPDATE raw_threads SET pos=?,boundary=? WHERE sid=?',
                   (pos,_boundary(f,pos),info['sid']))
        return result


def current(db, event=None, allow=None, skip=False, *, prepare=False):
    tid = os.getenv('CODEX_THREAD_ID')
    home = Path(os.getenv('CODEX_HOME') or Path.home()/'.codex')/'sessions'
    if event is not None:
        if (event.get('hook_event_name')!='Stop' or not event.get('cwd')
                or _resolved_path(event['cwd'])!=_resolved_path(PROJECT) or not event.get('transcript_path')
                or (tid and event.get('session_id')!=tid)):
            raise ValueError('无匹配的本项目 Stop 会话')
        tid = event.get('session_id')
    if not tid or not re.fullmatch('[a-fA-F0-9-]{36}',tid):
        raise ValueError('没有可核对的本地 Codex 会话号')
    if event is None:
        paths = list(home.glob('*/*/*/rollout-*-'+tid+'.jsonl'))
        if len(paths)!=1:
            raise ValueError('无法唯一定位当前会话日志')
        path = _resolved_path(paths[0])
    else:
        path = _resolved_path(event['transcript_path'])
    if not path.is_relative_to(_resolved_path(home)) or not path.name.endswith('-'+tid+'.jsonl'):
        raise ValueError('拒绝读取非当前会话日志')
    result = _sync(db,path,tid,PROJECT,allow,skip,prepare=prepare)
    if not skip:
        sid = db.execute("SELECT sid FROM raw_threads WHERE origin='Codex' AND source=?",(tid,)).fetchone()[0]
        receipt(db,sid,'Stop' if event is not None else 'sync')
    return result


def work_lines(data):
    if not isinstance(data,dict) or set(data)!={'thread','messages'} or not isinstance(data['messages'],list) or not data['messages']:
        raise ValueError('Work 需要 thread 和非空 messages')
    for msg in data['messages']:
        if (not isinstance(msg,dict) or set(msg)!={'id','speaker','text'}
                or not isinstance(msg['id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',msg['id'])
                or msg['speaker'] not in ('用户','Rin') or not isinstance(msg['text'],str)
                or not msg['text'].strip()):
            raise ValueError('每条需有固定 id、speaker 和逐字 text')
        yield Line(msg['id'],msg['id'],None,msg['speaker'],'work',msg['text'])


def split_work_attachment(body):
    """Strip Work attachment metadata, preserving examples inside Markdown fences."""
    out = []
    attached = False
    fence = None
    marker = '本条仅有截图。以下为截图可见文字。'
    attach_re = re.compile(r'^[ ]{0,3}>[ \t]+附件：\[[^\]\n]+\]\([^)\n]+\)'
                           r'(?P<transcript>。' + re.escape(marker) + r')?[ \t]*$')
    fence_re = re.compile(r'^(?:[ ]{0,3}>[ \t]?)*[ ]{0,3}(`{3,}|~{3,})(.*)$')
    after_link = False
    for line in body.split('\n'):
        m = fence_re.match(line)
        if fence:
            out.append(line)
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = None
            continue
        if m and (m[1][0]=='~' or '`' not in m[2]):
            fence = m[1]
        link = attach_re.fullmatch(line)
        if link:
            attached = after_link = True
            if link['transcript']:
                break
            continue
        if after_link and line.strip() in (marker,'> '+marker):
            break
        if line.strip():
            after_link = False
        out.append(line)
    return '\n'.join(out).strip('\n'), attached


def work_file(path):
    text = path.read_text(encoding='utf-8-sig')
    marks = list(re.finditer(r'^## (\d+) · (用户|Rin)[ \t]*$',text,re.M))
    if not marks or [int(m[1]) for m in marks]!=list(range(1,len(marks)+1)):
        raise ValueError('Work 导出需从 01 开始连续编号，缺号或乱序请先核对')
    messages = []
    for i,m in enumerate(marks):
        end = marks[i+1].start() if i+1<len(marks) else len(text)
        body,attached = split_work_attachment(text[m.end():end])
        messages.append(Line(str(i+1),str(i+1),None,m[2],'work',body,attached))
    return messages


def configure(commands):
    p = commands.add_parser('raw',help='原文兜底，独立于日记和交接')
    subs = p.add_subparsers(dest='action',required=True)
    for name in ('sync','work','push'):
        c = subs.add_parser(name)
        if name=='work':
            c.add_argument('thread')
            c.add_argument('file',type=Path)
        confirm = c.add_mutually_exclusive_group()
        confirm.add_argument('--approve',metavar='SID/M号',help='仅确认当前来源单条待确认内容')
        confirm.add_argument('--prepare',metavar='SID/M号',help='为缺少版本信息的旧位置绑定当前版本，仍需确认')
    for name in ('hook','pause','resume','skip','status','receipts','search','read','forget','export'):
        c = subs.add_parser(name)
        if name in ('status','receipts','search','read'):
            c.add_argument('--offset',type=int,default=0)
        if name in ('status','search'):
            c.add_argument('--sid',type=archive.ident)
        if name=='search':
            c.add_argument('phrase')
            reader.search_options(c)
        if name in ('read','forget'):
            c.add_argument('sid',type=archive.ident)
            c.add_argument('n',type=number,nargs='?' if name=='forget' else None)
        if name=='forget':
            c.add_argument('--confirm',action='store_true')
        if name=='export':
            c.add_argument('sid',type=archive.ident)
            c.add_argument('file',type=Path)


def query(db,x):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='raw_threads'").fetchone():
        return reader.EMPTY
    cap = x.cap-1
    if x.action=='receipts':
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='raw_receipts'").fetchone():
            return reader.EMPTY
        rows = db.execute('SELECT sid,method,stamp FROM raw_receipts ORDER BY stamp DESC')
        return reader.paginate(((f'{s} · {m} ',t) for s,m,t in rows),cap,x.offset,8)
    if x.action=='export':
        info = db.execute('SELECT * FROM raw_threads WHERE sid=?',(x.sid,)).fetchone()
        if not info:
            return reader.EMPTY
        if x.file.suffix.lower()!='.txt':
            raise ValueError('请选择新的 .txt 文件')
        with x.file.open('x',encoding='utf-8',newline='\n') as f:
            f.write(f"{x.sid} · {info['origin']} · {info['source']}\n")
            for r in db.execute('SELECT * FROM raw_lines WHERE sid=? ORDER BY n',(x.sid,)):
                f.write(f"\n{mid(r['n'])} · {r['speaker']} · {r['phase']} · {r['stamp'] or '时间未知'}\n")
                f.write(f"来源编号 {r['native']}\n")
                f.write((r['body'] if r['body'] is not None else '['+r['state']+']')+'\n')
                if r['attachment']:
                    f.write('[附件未存]\n')
        return '已导出该会话的原文文本'
    if x.action=='read':
        row = db.execute('SELECT * FROM raw_lines WHERE sid=? AND n=?',(x.sid,x.n)).fetchone()
        if not row:
            return reader.EMPTY
        label = f"{x.sid} / {mid(x.n)} · {row['speaker']} · {row['phase']} {row['stamp'] or ''}"
        if row['attachment']:
            label += ' · 附件未存'
        if row['body'] is None:
            return label+' · '+row['state']
        return reader.fragment(label,row['body'],cap,x.offset)
    if x.action=='search':
        if not x.phrase.strip():
            raise ValueError('原文检索需要短语')
        hits = reader.literal_messages(db,x.phrase,x.sid,raw=True)
        return reader.message_page(db,hits,x.phrase,min(299,cap),x.offset,3,raw=True,
                                   context=x.context,seen=reader.exclusions(x.seen),
                                   hybrid=getattr(x,'prepared',None),sid=x.sid,
                                   check=getattr(x,'check',False))
    if x.sid:
        rows = db.execute("""SELECT n,state,attachment FROM raw_lines
            WHERE sid=? AND (body IS NULL OR attachment=1) ORDER BY n""",(x.sid,))
        title = '缺失与附件位置'
        items = ((mid(n)+' ',state+(' · 附件未存' if att else '')) for n,state,att in rows)
        if not db.execute('SELECT 1 FROM raw_threads WHERE sid=?',(x.sid,)).fetchone():
            return reader.EMPTY
    else:
        title = '原文归档已暂停' if paused(db) else '原文归档未暂停'
        rows = db.execute("""SELECT t.sid,t.origin,count(l.body),count(l.n),sum(l.attachment)
            FROM raw_threads t LEFT JOIN raw_lines l ON l.sid=t.sid
            GROUP BY t.sid ORDER BY max(l.rowid) DESC""")
        items = ((f'{sid} {origin} ',f'正文 {n}/{total} · 含附件 {attachments or 0}')
                 for sid,origin,n,total,attachments in rows)
    return reader.paginate(items,cap,x.offset,12,title)


def paused(db):
    return db.execute('SELECT 1 FROM raw_pauses WHERE stop IS NULL').fetchone()


def sync_controls(root, sid, tid, pause, resume, veto):
    """Optional desktop bridge. Synchronize controls without reading message bodies."""
    with archive.connect(root, write=True, existing=True) as db:
        tables(db)
        source = thread(db, "Codex", sid)["sid"]
        if veto:
            fresh = db.execute("INSERT OR IGNORE INTO raw_skips VALUES(?,?)", (source, tid)).rowcount
            if fresh and pause and not paused(db):
                db.execute("INSERT INTO raw_pauses VALUES(?,NULL)", (utc(),))
            elif fresh and resume:
                db.execute("UPDATE raw_pauses SET stop=? WHERE stop IS NULL", (utc(),))
        return (bool(paused(db)), db.execute("SELECT max(stop) FROM raw_pauses").fetchone()[0],
                [r[0] for r in db.execute("SELECT turn FROM raw_skips WHERE sid=?", (source,))])


def run(root,x):
    if x.action in ('status','receipts','read','search','export'):
        with archive.connect(root) as db:
            return query(db,x)
    data = None
    if x.action in ('push','hook'):
        if sys.stdin.isatty():
            raise ValueError('需要 UTF-8 JSON 标准输入')
        data = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        if not isinstance(data,dict):
            raise ValueError('需要 JSON 对象')
    with archive.connect(root,write=True,existing=True) as db:
        tables(db)
        if x.action=='pause':
            if not paused(db):
                db.execute('INSERT INTO raw_pauses VALUES(?,NULL)',(utc(),))
            return '已暂停原文归档'
        if x.action=='resume':
            db.execute('UPDATE raw_pauses SET stop=? WHERE stop IS NULL',(utc(),))
            return '已恢复原文归档'
        if x.action=='forget':
            if not x.confirm:
                raise ValueError('删除不可逆，请核对范围后加 --confirm')
            count = db.execute("""UPDATE raw_lines SET body=NULL,state='已删除'
                WHERE sid=? AND (? IS NULL OR n=?)""",(x.sid,x.n,x.n)).rowcount
            return f'已清除 {count} 个位置，保留去重编号。请另行清理来源和备份。'
        if paused(db):
            return '已暂停原文归档'
        prepare = getattr(x,'prepare',None)
        target = prepare or getattr(x,'approve',None)
        if x.action in ('sync','hook','skip'):
            return current(db,data,target,x.action=='skip',prepare=prepare is not None)
        if x.action=='push':
            rows = list(work_lines(data))
            source = data['thread']
        else:
            rows = work_file(x.file)
            source = x.thread
        info = thread(db,'Work',source)
        result = append(db,info['sid'],rows,target,prepare=prepare is not None)
        receipt(db,info['sid'],x.action)
        return result
