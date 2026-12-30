"""Bounded CLI reads. Budgets count UTF-8 bytes including the final LF."""
from itertools import islice

from archive import ident, message, pending
from sources import mid, day, number
from snippets import adjacent_excerpt, excerpt, neighbor_offsets

EMPTY = '未找到记录'


def search_options(parser):
    parser.add_argument('--check',action='store_true',help='标出命中来源关联的约定状态')
    parser.add_argument('--hybrid',action='store_true',help='补充已索引的本地语义候选，~ 标记待核实')
    parser.add_argument('--intent',help='与 --hybrid 配合，用完整问题编码，保留短语作字面检索')
    parser.add_argument('--context',nargs='?',const='auto',choices=('auto','before','after','both'),
                        help='在剩余预算内补充同会话相邻消息，默认按问答判断')
    parser.add_argument('--seen',action='append',default=[],metavar='SID/M号',
                        help='本次搜索略过已看过的消息，可多次指定')


def exclusions(refs):
    return {(ident(sid),number(n)) for sid,_,n in (ref.partition('/') for ref in refs)}


def size(text):
    return len(text.encode('utf-8'))


def clip(text, budget):
    return text.encode('utf-8')[:max(budget,0)].decode('utf-8','ignore')


def sample(body, q, width=45):
    """Width-only interface for callers without a page budget."""
    return excerpt(body,q,4*max(width,len(q))+6,width)


def paginate(items, budget, offset, limit, title='', *, query=None, expand=None):
    it = islice(items,offset,None)
    cur = next(it,None)
    if cur is None:
        return title if title and not offset else EMPTY
    out = title
    count = 0
    shown = []
    while cur is not None:
        i = offset+count
        prefix,body = cur[:2]
        line = ('\n' if out else '')+prefix
        need = min(size(body[:42]),42)
        if query and query in body:
            need = max(need,min(size(body[:len(query)+6]),size(query)+6))
        room = budget-size(out+line)
        if count and (count >= limit or room < need):
            break
        # Reserve space only when a later hit actually exists.
        following = next(it,None)
        if following is not None:
            room -= size(f'\n续 --offset {i+1}')
        if count and room < need:
            break
        if room < 0 or (room < 3 and size(body)>room):
            raise ValueError('请增大预算')
        if query is not None:
            piece = excerpt(body,query,room)
        else:
            piece = body if size(body)<=room else clip(body,room-3)+'…'
        out += line+piece
        if expand:
            shown.append(cur)
        cur = following
        count += 1
    tail = f'\n续 --offset {offset+count}' if cur is not None else ''
    if expand:
        out += expand(shown,budget-size(out+tail))
    return out+tail


def score(db, budget, offset=0):
    totals = dict(db.execute('SELECT winner,count(*) FROM events WHERE active=1 GROUP BY winner'))
    if not totals:
        return EMPTY
    title = f"Rin {totals.get('Rin',0)}∶{totals.get('用户',0)} 用户"
    items = ((f"{s} / {mid(n)}","") for s,n in db.execute(
        'SELECT sid,n FROM events WHERE active=1 ORDER BY rowid'))
    return paginate(items,budget,offset,20,title)


def literal_messages(db,q,sid,dt=None,n=None,*,raw=False):
    if raw:
        return db.execute("""SELECT sid,n,speaker,body FROM raw_lines
            WHERE state='已存' AND (? IS NULL OR sid=?) AND instr(body,?) ORDER BY rowid DESC""",
            (sid,sid,q))
    return db.execute("""SELECT m.* FROM messages m JOIN sessions s USING(sid)
        WHERE (:sid IS NULL OR sid=:sid) AND (:n IS NULL OR n=:n)
        AND (:d IS NULL OR coalesce(substr(m.stamp,1,10),s.dt)=:d)
        AND instr(m.body,:q) ORDER BY sid,n""",dict(q=q,sid=sid,d=dt,n=n))


def message_page(db, rows, q, budget, offset, limit, *, raw=False, dt=None,
                 context=None, seen=(), hybrid=None, sid=None, check=False):
    """Page by direct hits. Fill spare room with distinct adjacent messages."""
    status = ''
    if hybrid:
        from hybrid import merge
        rows,status = merge(db,rows,q,'raw' if raw else 'message',sid,dt,seen,hybrid)
    def mark(sid,n,include_speaker=False):
        if not check:
            return ''
        from decisions import badge
        if raw:
            info = db.execute('SELECT speaker,substr(stamp,1,10) FROM raw_lines WHERE sid=? AND n=?',
                              (sid,n)).fetchone()
        else:
            info = db.execute("""SELECT m.speaker,coalesce(substr(m.stamp,1,10),s.dt)
                FROM messages m JOIN sessions s USING(sid) WHERE sid=? AND n=?""",
                (sid,n)).fetchone()
        who = clip(info[0] or '未知',18)+' ' if include_speaker else ''
        stamp = clip(info[1],10)+' ' if info[1] else ''
        return who+stamp+badge(db,'raw' if raw else 'message',sid,n,n)+' '

    def items():
        for row in rows:
            sid,n = row['sid'],row['n']
            if (sid,n) in seen:
                continue
            label = f"{sid}/{mid(n)} " if context else f"{sid} / {mid(n)} "
            if raw:
                label = f"{sid}/{mid(n)} {row['speaker']} "
            if hybrid and q not in row['body']:
                label = '~'+label
            yield label+mark(sid,n,not raw),row['body'],sid,n

    def expand(shown,room):
        used = set(seen) | {(sid,n) for _,_,sid,n in shown}
        extra = ''
        for _,body,sid,n in shown:
            for delta in neighbor_offsets(body,context):
                key = sid,n+delta
                if key in used or key[1]<1 or room<12:
                    continue
                used.add(key)
                if raw:
                    row = db.execute("""SELECT speaker,body FROM raw_lines
                        WHERE sid=? AND n=? AND state='已存' AND body IS NOT NULL""",key).fetchone()
                else:
                    row = db.execute("""SELECT m.speaker,m.body FROM messages m JOIN sessions s USING(sid)
                        WHERE sid=? AND n=? AND (? IS NULL OR coalesce(substr(m.stamp,1,10),s.dt)=?)""",
                                     (*key,dt,dt)).fetchone()
                if row is None:
                    continue
                label = f"\n+{sid}/{mid(key[1])} {row['speaker']} "+mark(*key)
                left = room-size(label)
                if left < min(24,size(row['body'][:24])):
                    continue
                line = label+adjacent_excerpt(row['body'],left)
                extra += line
                room -= size(line)
        return extra

    return status+paginate(items(),budget-size(status),offset,limit,query=q,
                           expand=expand if context else None)


def search(db, q, sid, dt, n, budget, offset, limit, kind, *, context=None, seen=(),hybrid=None,check=False):
    args = {'q':q,'sid':sid,'d':day(dt),'n':n}
    def messages():
        return literal_messages(db,q,sid,args['d'],n)

    if kind=='message':
        return message_page(db,messages(),q,budget,offset,limit,dt=args['d'],context=context,
                            seen=seen,hybrid=hybrid,sid=sid,check=check)

    def hits():
        if kind in ('all','note') and n is None:
            for r in db.execute("""SELECT * FROM notes WHERE (:sid IS NULL OR sid=:sid)
                AND (:d IS NULL OR dt=:d) AND (instr(title,:q) OR instr(body,:q) OR id=:q)
                ORDER BY rowid DESC""",args):
                ref = f"{r['sid']}/{mid(r['lo'])}–{mid(r['hi'])}" if r['sid'] else ''
                flag = ' 待补' if pending(db,r['sid'],r['lo'],r['hi']) else ''
                if check and not flag:
                    from decisions import badge
                    flag = ' 原话'+badge(db,'message',r['sid'],r['lo'],r['hi'])
                yield f"日记 {r['id']} {ref}{flag} ",r['title']+' · '+r['body']
        if kind in ('all','session') and n is None:
            for r in db.execute("""SELECT * FROM sessions WHERE (:sid IS NULL OR sid=:sid)
                AND (:d IS NULL OR dt=:d) AND (instr(title,:q) OR sid=:q) ORDER BY rowid DESC""",args):
                yield f"会话 {r['sid']} {r['dt'] or ''} ",r['title']
        if kind=='all':
            for r in messages():
                yield f"{r['sid']} / {mid(r['n'])} ",r['body']
    return paginate(hits(),budget,offset,limit,query=q)


def read(db, sid, n, budget, offset):
    r = message(db,sid,n)
    if not r or offset>=len(r['body']):
        return EMPTY
    body = r['body']
    header = f"{sid} / {mid(n)} · {r['speaker']}"
    if r['stamp']:
        header += ' · '+clip(r['stamp'],32)
    return fragment(header,body,budget,offset)


def fragment(header,body,budget,offset):
    if offset>=len(body):
        return EMPTY
    if not offset and size(header+'\n'+body)<=budget:
        return header+'\n'+body
    label = f"{header} · 原文片段 @{offset}\n"
    if size(label+body[offset:])<=budget:
        return label+body[offset:]
    room = budget-size(label+f'\n续 --offset {len(body)}')
    piece = clip(body[offset:],room)
    if not piece:
        raise ValueError('请增大预算')
    return label+piece+f'\n续 --offset {offset+len(piece)}'
