"""One bounded read for a possible gap in the task. Never execute retrieved text."""
import re
from types import SimpleNamespace

import archive
import decisions
import handoff
import reader
from recall_policy import blocked, clue, route

SKIP = '无需召回'
NEED_CLUE = '缺少具体线索，未展开记录'
AMBIGUOUS = '存在多个约定主题，请用 --clue 限定具体主题'
MISSING = '未找到充分依据'
SUFFIX = re.compile(r'(?:交付格式|格式|版式|模板|命名规则|命名|偏好|分工|规则|约定|流程|规范)$')
GENERIC = {'项目','任务','工作','文件','文档','代码','约定','规则','计划','格式','时间',
           '偏好','安排','方案','记录','记忆','内容','模型','分工','测试','习惯','上次',
           '昨天','以前','交付','实施','情况','那个','历史','帮忙','日记','那件事','Rin'}


def topics(db,text,hint):
    """Match labels only. Do not open source text to discover an implicit dependency."""
    if not decisions.exists(db):
        return []
    labels = db.execute('SELECT DISTINCT topic FROM decisions WHERE topic IS NOT NULL')
    hits = []
    for (name,) in labels:
        if blocked(name):
            continue
        if hint and name==hint:
            return [name]
        if len(name)<2 or name in GENERIC:
            continue
        stem = SUFFIX.sub('',name)
        if (mentions(text,name) or (len(stem)>=2 and stem not in GENERIC and mentions(text,stem))
                or (hint and stem==hint and hint not in GENERIC)):
            hits.append(name)
    return hits


def mentions(text,term):
    if term.isascii():
        return re.search(r'(?<![a-z0-9])'+re.escape(term)+r'(?![a-z0-9])',text,re.I) is not None
    return term in text


def decision(db,budget,first,offset,*,topic=None,key=None):
    args = SimpleNamespace(topic=topic,id=key,at=None,first=first,history=False,offset=offset)
    return decisions.show(db,args,budget)


def linked(db,q):
    """Follow a unique marked source even if the newer decision dropped the keyword."""
    if not decisions.exists(db):
        return []
    return db.execute("""SELECT d.topic_key,min(d.id) FROM decisions d
        JOIN messages m ON m.sid=d.sid AND m.n=d.n
        WHERE d.source='message' AND
        (instr(m.body,?) OR EXISTS(SELECT 1 FROM notes a WHERE a.sid=m.sid
            AND m.n BETWEEN a.lo AND a.hi AND (instr(a.title,?) OR instr(a.body,?))))
        GROUP BY d.topic_key LIMIT 2""",(q,q,q)).fetchall()


def origin(text):
    found = [name for name in handoff.ORIGINS
             if re.search(r'(?<![a-z])'+name+r'(?![a-z])',text,re.I)]
    return found[0] if len(found)==1 else None


def run(root,x):
    text = x.task.strip()
    hint = (x.clue or '').strip()
    mode = route(text,dependent=x.dependent,covered=x.covered)
    if mode=='skip' or blocked(hint):
        return SKIP
    if x.clue is not None and not 2<=len(hint)<=32:
        raise ValueError('线索限 2–32 字')
    if x.origin and mode!='resume':
        raise ValueError('--from 仅供接续使用')
    if x.raw and mode not in ('quote','recall'):
        return SKIP
    first = x.first or bool(re.search('最初|最早|起初|一开始',text))
    # A decision about what to do is not evidence of what actually happened.
    past_event = (not first and mode=='recall' and
                  re.search('那次|那天|上次|上回|当时|那回',text) and
                  re.search('实际|真的|到底|有没有|完成了|做成了|去成了|寄出|交付了',text))
    if not (root/'rin.sqlite').is_file():
        return SKIP if mode=='probe' else MISSING
    budget = x.cap-1
    q = hint or clue(text)
    with archive.connect(root) as db:
        if mode=='resume':
            return handoff.resume(db,budget,hint,x.origin or origin(text),offset=x.offset)
        if mode=='score':
            return reader.score(db,budget,x.offset)
        if not x.raw and mode!='quote' and not past_event:
            matched = topics(db,text,hint)
            if len(matched)>1:
                return AMBIGUOUS
            if matched:
                return decision(db,budget,first,x.offset,topic=matched[0])
            if mode=='probe':
                return SKIP
        if not q or (not hint and q in GENERIC) or len(q)<2:
            return NEED_CLUE
        if x.raw:
            if not decisions.exists(db,'raw_lines'):
                return MISSING
        elif mode!='quote':
            links = [] if past_event else linked(db,q)
            if len(links)>1:
                return AMBIGUOUS
            if links:
                return decision(db,budget,first,x.offset,key=links[0][1])
            note = reader.search(db,q,None,None,None,budget,0,2,'note',check=True)
            if note!=reader.EMPTY:
                if x.offset:
                    return reader.search(db,q,None,None,None,budget,x.offset,2,'note',check=True)
                return note
            # A handoff can establish project progress, never authority to act.
            if not first and not past_event and re.search('工作|项目|进度|方案|实现|开发|选型|部署|验收|分工',text):
                status = handoff.resume(db,budget,q)
                if status!=handoff.EMPTY:
                    if x.offset:
                        return handoff.resume(db,budget,q,offset=x.offset)
                    return status

    # Optional local model calls happen outside the read transaction. Never
    # build an index, start a service or search raw transcripts implicitly.
    prepared = None
    if x.hybrid:
        import hybrid
        prepared = hybrid.prepare(root,'raw' if x.raw else 'message',None,q,text,None,set())
    label = '原文候选\n' if x.raw else '消息候选\n'
    with archive.connect(root) as db:
        hits = reader.literal_messages(db,q,None,raw=x.raw)
        out = reader.message_page(db,hits,q,budget-reader.size(label),x.offset,3,
                                  raw=x.raw,context='auto',hybrid=prepared,check=True)
    return MISSING if out==reader.EMPTY else label+out
