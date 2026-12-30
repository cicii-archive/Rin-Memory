"""Rin Archive Lite · local CLI for Windows / Python 3.10+."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
import zipfile

import archive as a
import handoff
import reader
import rawlog
from remember import remember
from book import export
from sources import number, day

HOME = Path(__file__).resolve().parent/'archive'


def cli():
    p = argparse.ArgumentParser(description='Rin · 本机档案')
    p.add_argument('--home',type=Path,default=HOME,help='档案目录')
    p.add_argument('--cap',type=int,default=1500,help='单次输出的 UTF-8 字节上限')
    p.add_argument('--meter',metavar='已用/总量',help='回忆时累计 UTF-8 输出字节，续查沿用返回值')
    sub = p.add_subparsers(dest='cmd',required=True)
    rawlog.configure(sub)
    def command(name,help):
        return sub.add_parser(name,help=help)
    def page(c):
        c.add_argument('--offset',type=int,default=0)
    def source(c):
        c.add_argument('sid',type=a.ident)
        c.add_argument('n',type=number)

    c = command('remember','从标准输入保存选定的原话与感想，限已有库')
    c.add_argument('--confirmed',action='store_true',help='仅在用户已明确同意本条敏感记录时使用')
    c = command('handoff','从标准输入保存工作交接，限已有库')
    c.add_argument('--confirmed',action='store_true',help='仅在用户已明确同意本条敏感记录时使用')
    c.add_argument('--reply-to',type=a.ident,help='接续同主题的交接编号')
    c = command('mark','从标准输入标注明确约定的原话及关系')
    c.add_argument('--verified',action='store_true',help='已核对原话、日期、关系及范围')
    c.add_argument('--confirmed',action='store_true',help='仅用于已获本条同意的敏感资料')
    c = command('resolve','查看已标注约定的状态与原话')
    key = c.add_mutually_exclusive_group(required=True)
    key.add_argument('topic',nargs='?')
    key.add_argument('--id',type=a.ident,help='按标注编号找到所属主题')
    when = c.add_mutually_exclusive_group()
    when.add_argument('--first',action='store_true',help='最初生效的原始约定')
    when.add_argument('--history',action='store_true',help='列出标注和关系')
    c.add_argument('--at',type=day,help='截至哪一天，默认今天')
    page(c)
    c = command('recall','根据任务按需查一页证据，不写入档案')
    c.add_argument('task',help='仅提供与缺口有关的简短任务')
    c.add_argument('--clue',help='已知主题或有辨识度的短语')
    c.add_argument('--dependent',action='store_true',help='已判断任务依赖缺失的历史信息')
    c.add_argument('--covered',action='store_true',help='已有充分依据，跳过查询')
    c.add_argument('--first',action='store_true',help='查最初版本')
    c.add_argument('--from',dest='origin',choices=handoff.ORIGINS,help='接续时限定来源')
    c.add_argument('--raw',action='store_true',help='明确需要从已存原文补查')
    c.add_argument('--hybrid',action='store_true',help='消息检索可用本机已建索引')
    page(c)
    c = command('resume','按写入顺序查看最近一条匹配的交接')
    c.add_argument('phrase',nargs='?',default='')
    c.add_argument('--from',dest='origin',choices=handoff.ORIGINS)
    c.add_argument('--id',type=a.ident)
    page(c)
    c = command('import','归档原件')
    c.add_argument('sid',type=a.ident)
    c.add_argument('file',type=Path)
    c.add_argument('--title')
    c.add_argument('--date')
    c.add_argument('--through',type=number)
    c.add_argument('--document',action='store_true')
    c = command('note','写感想或修订日记')
    c.add_argument('id')
    c.add_argument('title')
    body = c.add_mutually_exclusive_group(required=True)
    body.add_argument('--body')
    body.add_argument('--file',type=Path)
    src = c.add_mutually_exclusive_group(required=True)
    src.add_argument('--source',nargs=3,metavar=('SID','FROM','TO'))
    src.add_argument('--pending',action='store_true')
    c.add_argument('--date')
    c.add_argument('--revise',action='store_true')
    c = command('search','查片段')
    c.add_argument('phrase',nargs='?',default='')
    c.add_argument('--sid',type=a.ident)
    c.add_argument('--date')
    c.add_argument('--mid',type=number)
    c.add_argument('--kind',choices=['all','note','message','session'],default='all')
    c.add_argument('--limit',type=int,default=3)
    c.add_argument('--budget',type=int,default=300)
    reader.search_options(c)
    page(c)
    c = command('index','按会话增量建本机 BGE-M3 索引，使用已启动的 Ollama')
    c.add_argument('source',choices=['message','raw'])
    c.add_argument('sid',type=a.ident)
    c = command('read','核对单条原话')
    source(c)
    page(c)
    c = command('concede','人工确认认输')
    c.add_argument('id')
    source(c)
    c.add_argument('--confirm',action='store_true')
    command('undo','撤销计分').add_argument('id')
    page(command('score','比分与来源'))
    for name,desc in [('export','生成 HTML 阅读本'),('backup','备份为 ZIP'),('restore','恢复到新目录')]:
        command(name,desc).add_argument('file',type=Path)
    c = command('delete','永久移除日记或会话及关联记录')
    c.add_argument('kind',choices=['note','session','handoff'])
    c.add_argument('key',type=a.ident)
    c.add_argument('--confirm',action='store_true')
    return p


def run(x):
    x = argparse.Namespace(**vars(x))
    root = x.home.resolve()
    if x.cap < 192 or getattr(x,'offset',0)<0:
        raise ValueError('上限至少 192，偏移量不能为负')
    if getattr(x,'intent',None) is not None and (not x.hybrid or not x.intent.strip()):
        raise ValueError('--intent 需要完整问题和 --hybrid')
    if x.cmd!='recall' and getattr(x,'hybrid',False) and not x.phrase.strip():
        raise ValueError('混合检索需要短语')
    if x.cmd=='search':
        if x.budget<192 or x.limit<1:
            raise ValueError('检索预算至少 192，条数至少 1')
        if x.check and x.kind not in ('message','note'):
            raise ValueError('--check 需指定 --kind message 或 --kind note')
        if (x.context or x.seen or x.hybrid) and x.kind!='message':
            raise ValueError('补充上下文、混合检索或排除消息请使用 --kind message')
        x.cap = min(x.cap,x.budget)
    if x.cmd in ('resolve','recall') or (x.cmd=='raw' and x.action=='search'):
        x.cap = min(x.cap,300)
    if x.meter is None:
        return dispatch(root,x)
    if x.cmd not in ('search','read','resume','score','resolve','recall') and not (
            x.cmd=='raw' and x.action in ('search','read')):
        raise ValueError('--meter 仅供检索、阅读、接续和查分使用')
    parts = x.meter.split('/')
    if len(parts)!=2 or not all(p.isdecimal() and len(p)<=12 for p in parts):
        raise ValueError('累计预算格式如 --meter 0/900')
    used,total = map(int,parts)
    if used>total or total<192:
        raise ValueError('总预算至少 192 字节，已用不能超过总量')
    remaining = total-used
    if remaining<192:
        raise ValueError('剩余预算不足 192 字节，已停止查询')
    def footer(value):
        return f'\n[{value:0{len(str(total))}d}/{total}]'
    allowance = min(x.cap,remaining)
    x.cap = allowance-reader.size(footer(0))
    out = dispatch(root,x)
    spent = reader.size(out+footer(0))+1
    if spent>allowance:
        raise ValueError('返回超限，请增大预算')
    x.cap = allowance
    return out+footer(used+spent)


def dispatch(root,x):
    cmd = x.cmd
    if cmd=='recall':
        import recall
        return recall.run(root,x)
    if cmd=='index':
        import hybrid
        return hybrid.build(root,x.source,x.sid)
    x.prepared = None
    if getattr(x,'hybrid',False) and getattr(x,'mid',None) is None and (root/'rin.sqlite').is_file():
        import hybrid
        x.prepared = hybrid.prepare(root,'raw' if cmd=='raw' else 'message',x.sid,x.phrase,
                                    x.intent,day(getattr(x,'date',None)),reader.exclusions(x.seen))
    if cmd=='raw':
        return rawlog.run(root,x)
    if cmd in ('remember','handoff','mark'):
        if sys.stdin.isatty():
            raise ValueError('请通过标准输入提供 UTF-8 JSON，格式见 docs/legacy.md')
        try:
            data = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        except (UnicodeError,json.JSONDecodeError):
            raise ValueError('输入不是有效的 UTF-8 JSON，未保存') from None
        if cmd=='handoff':
            return handoff.save(root,data,x.confirmed,x.reply_to)
        if cmd=='mark':
            import decisions
            return decisions.mark(root,data,x.verified,x.confirmed)
        return remember(root,data,x.confirmed)
    if cmd=='restore':
        return a.restore(root,x.file)
    if cmd=='backup':
        return a.backup(root,x.file)
    if cmd=='delete':
        if x.kind=='handoff':
            return handoff.remove(root,x.key,x.confirm)
        return a.remove(root,x.kind,x.key,x.confirm)
    if cmd in ('read','search','score') and not (root/'rin.sqlite').exists():
        return reader.EMPTY
    with a.connect(root,cmd in ('import','note','concede','undo')) as db:
        if cmd=='resolve':
            import decisions
            return decisions.show(db,x,x.cap-1)
        if cmd=='resume':
            return handoff.resume(db,x.cap-1,x.phrase,x.origin,x.id,x.offset)
        if cmd=='import':
            return a.ingest(db,root,x.sid,x.file,x.title,x.date,x.through,x.document)
        if cmd=='note':
            text = x.file.read_text(encoding='utf-8-sig') if x.file else x.body
            refs = (x.source[0],number(x.source[1]),number(x.source[2])) if x.source else ()
            return a.save_note(db,x.id,x.title,x.date,text,*refs,revise=x.revise)
        if cmd=='concede':
            return a.concede(db,x.id,x.sid,x.n,x.confirm)
        if cmd=='undo':
            return a.undo(db,x.id)
        if cmd=='export':
            return export(db,x.file)
        if cmd=='search':
            return reader.search(db,x.phrase,x.sid,x.date,x.mid,x.cap-1,x.offset,x.limit,x.kind,
                                 context=x.context,seen=reader.exclusions(x.seen),hybrid=x.prepared,
                                 check=x.check)
        if cmd=='read':
            return reader.read(db,x.sid,x.n,x.cap-1,x.offset)
        if cmd=='score':
            return reader.score(db,x.cap-1,x.offset)


def main():
    args = cli().parse_args()
    code = 0
    try:
        out = run(args)
        if reader.size(out)+1>args.cap:
            raise ValueError('返回超限，请增大 --cap')
    except (ValueError,OSError,sqlite3.Error,zipfile.BadZipFile,KeyError,TypeError,AttributeError) as exc:
        if args.cmd=='raw' and args.action=='hook':
            print('Rin 原文归档未完成，请在项目中运行 raw sync 核对。',file=sys.stderr)
            return 1
        out = reader.clip('错误 · '+str(exc),max(0,args.cap-1))
        code = 1
    if args.cmd=='raw' and args.action=='hook':
        return 0
    sys.stdout.reconfigure(encoding='utf-8',newline='\n')
    print(out)
    return code


if __name__=='__main__':
    sys.exit(main())
