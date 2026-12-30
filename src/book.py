"""Write a portable, script-free reading copy."""
from html import escape
from sources import mid, gaps
from archive import pending

HEAD = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rin · 共同日记</title>
<style>
*{box-sizing:border-box}body{margin:auto;padding:3rem 6%;max-width:880px;background:#fbf7ef;
color:#352e2b;font:17px/1.9 system-ui,"Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
h1,h2,h3{font-family:Georgia,"Songti SC",serif;line-height:1.4}h1{font-size:2.4em;margin:.2em 0}
h2{border-top:1px solid #d6c9b5;padding-top:1em;margin:2em 0 1em}
small,footer{color:#796956;font-size:.84em}a{color:#1b635c;text-underline-offset:.22em}
article{padding:1.1em 0;border-bottom:1px dotted #cfbda7;scroll-margin-top:4em}
article:target{background:#ffe9bc;box-shadow:0 0 0 .6em #ffe9bc}
nav{display:flex;gap:1em;flex-wrap:wrap}p{white-space:pre-wrap;margin:.6em 0}
b{color:#944627}aside{padding:.6em 0;font-size:.9em}details{margin-top:1em}
summary{cursor:pointer;color:#1b635c}header{letter-spacing:.15em;font-size:.8em;color:#944627}
</style><body id="top"><header>RIN　/　私人档案</header><h1>共同日记</h1>
<nav><a href="#notes">日记</a><a href="#index">原文目录</a><a href="#events">比分</a></nav>"""


def ref(sid,n,label=None):
    return f'<a href="#s-{sid}-{mid(n)}">{label or mid(n)}</a>'


def render(db):
    yield HEAD
    notes = list(db.execute('SELECT * FROM notes ORDER BY dt DESC,rowid DESC'))
    sessions = list(db.execute('SELECT * FROM sessions ORDER BY sid'))
    yield '<h2 id="notes">日记</h2>'
    for r in notes:
        yield f'<div><small>{r["dt"] or "日期未知"}</small>　<a href="#d-{r["id"]}">{escape(r["title"])}</a></div>'
    for key,title,dt,body,sid,lo,hi in notes:
        yield f'<article id="d-{key}"><small>{key}　{dt or "日期未知"}　/　感想</small>'
        yield f'<h3>{escape(title)}</h3><p>{escape(body)}</p><aside>'
        if sid:
            yield f'来源 {sid} / {mid(lo)}–{mid(hi)}　'
            for n, in db.execute('SELECT n FROM messages WHERE sid=? AND n BETWEEN ? AND ? ORDER BY n',(sid,lo,hi)):
                yield ref(sid,n)+' '
        if pending(db,sid,lo,hi):
            yield '<b>原文待补</b>'
        yield '</aside></article>'
    yield '<h2 id="index">原文目录</h2>'
    for sid,title,dt,*_ in sessions:
        yield f'<div><a href="#s-{sid}">{sid}　{escape(title)}</a>　<small>{dt or "日期未知"}</small></div>'
    yield '<h2 id="events">比分</h2>'
    totals = dict(db.execute('SELECT winner,count(*) FROM events WHERE active=1 GROUP BY winner'))
    yield f"<strong>Rin {totals.get('Rin',0)}∶{totals.get('用户',0)} 用户</strong>" if totals else '未找到记录'
    for key,sid,n,winner,active in db.execute('SELECT * FROM events ORDER BY rowid'):
        yield f'<div>{key} · {winner} {"＋1" if active else "已撤销"}　{sid} / {ref(sid,n)}</div>'
    for sid,title,dt,digest,name,through in sessions:
        numbers = [r[0] for r in db.execute('SELECT n FROM messages WHERE sid=? ORDER BY n',(sid,))]
        yield f'<h2 id="s-{sid}">{sid}　{escape(title)}</h2>'
        yield f'<small>{dt or "日期未知"} · {len(numbers)} 条 · {escape(name)}</small>'
        missing = list(gaps(numbers,through))
        if missing:
            yield '<div><b>缺失　'+'、'.join(missing)+'</b></div>'
        yield f'<details><summary>原件位置及 SHA-256</summary>originals/{digest}</details>'
        for i,(_,n,speaker,body,stamp) in enumerate(db.execute('SELECT * FROM messages WHERE sid=? ORDER BY n',(sid,))):
            yield f'<article id="s-{sid}-{mid(n)}"><small>原文　{mid(n)}　</small><b>{escape(speaker)}</b> <small>{escape(stamp or "")}</small>'
            yield f'<p>{escape(body)}</p><nav>'
            if i:
                yield ref(sid,numbers[i-1],'上一条')
            if i+1<len(numbers):
                yield ref(sid,numbers[i+1],'下一条')
            yield ref(sid,numbers[0],'从头读')
            yield '<a href="#top">回目录</a></nav></article>'
    yield '</body></html>'


def export(db,target):
    if target.suffix.lower() != '.html':
        raise ValueError('请选择新的 .html 文件名')
    with target.open('x',encoding='utf-8',newline='\n') as f:
        for chunk in render(db):
            f.write(chunk+'\n')
    return '已导出离线阅读本'
