"""Convert locally selected excerpts into ordered records. Never execute source markup."""
import re
from html.parser import HTMLParser
from datetime import date

NUMBER = re.compile(r'(?:(?:msg|message)[-_]?)?m?([0-9]{1,8})', re.I)
NAMED = r'使用者|用户|Rin|助手|user|assistant|ChatGPT|我|你'
LINE = re.compile(
    rf'^(?:#{{1,6}}\s+|[-*] )?(?:\*\*)?(?:'
    rf'\[?(M[0-9]{{1,8}})\]?(?:\*\*)?(?:\s*[·|：:—-]\s*|\s+|$)'
    rf'(?:\*\*)?([^：:\n]{{1,32}}?)(?=\*\*|[：:]|$)|({NAMED})(?=\*\*|[：:]))'
    rf'(?:\*\*)?[：:]?(?:\*\*)? ?', re.I)
LABEL = re.compile(rf'^(?:M\d+\s*[·|—-]?\s*)?({NAMED})(?:[：:]\s?|\n|$)', re.I)
QUOTED = re.compile(rf'^(?:- )?(M[0-9]{{1,8}})\s*·\s*({NAMED})「(.*)」$', re.I)


def mid(n):
    return f"M{n:02d}"


def number(value):
    match = NUMBER.fullmatch(value.strip())
    if not match or not int(match[1]):
        raise ValueError("需要正整数消息号，如 M01")
    return int(match[1])


def day(value):
    return date.fromisoformat(value).isoformat() if value else None


def plain(text):
    result = []
    lines = text.split('\n')
    last = 0
    for i, line in enumerate(lines):
        quoted = QUOTED.match(line)
        match = quoted or LINE.match(line)
        if not match:
            continue
        if not result and any(s.strip() for s in lines[:i]):
            # Do not silently discard a prose preamble.
            if any(s.strip() and not s.startswith('#') for s in lines[:i]):
                raise ValueError("首条消息前有正文，请分开导入或改用 --document")
        last = number(match[1]) if match[1] else last + 1
        first = quoted[3] if quoted else line[match.end():]
        result.append((i, last, (match[2] or match[3]).strip(), first))
    if not result:
        return [(1, "未知", text, None)]
    rows = []
    for j, (i, n, speaker, first) in enumerate(result):
        end = result[j+1][0] if j+1 < len(result) else len(lines)
        block = ([first] if first else []) + lines[i+1:end]
        while block and block[-1] == '':
            block.pop()
        rows.append((n, speaker, '\n'.join(block), None))
    return rows


class Anchors(HTMLParser):
    blocks = set('article section div p blockquote header footer li h1 h2 h3 h4 h5 h6 pre tr dt dd'.split())
    containers = {'article', 'section', 'div', 'li', 'tr', 'blockquote', 'p'}
    skip = {'script', 'style', 'nav', 'template', 'head', 'noscript'}
    decoration = {'header','h1','h2','h3','h4','h5','h6'}

    def __init__(self):
        super().__init__()
        self.rows = []
        self.hidden = 0
        self.stack = []
        self.n = None
        self.end_depth = None
        self.label_tag = None
        self.time = None

    def _start_message(self, n, tag):
        if self.n is not None and self.end_depth is not None:
            raise ValueError(f"{mid(self.n)} 内嵌套了 {mid(n)}，请核对消息边界")
        self.finish()
        self.n = n
        self.speaker = ''
        self.when = None
        self.label_tag = self.time = None
        self.parts = []
        # Numbered containers own their subtree. A standalone marker ends at the next ID.
        self.end_depth = len(self.stack)+1 if tag in self.containers else None

    def _ignored(self, tag):
        return tag in self.skip or (tag=='footer' and self.end_depth is None)

    def finish(self):
        if self.n is None:
            return
        body = ''.join(self.parts).strip()
        body = re.sub(rf'^M0*{self.n}\b\s*[·|—-]?\s*', '', body, flags=re.I)
        label = LABEL.match(body)
        speaker = self.speaker
        if label:
            speaker = speaker or label[1]
            if speaker.casefold() == label[1].casefold() or (
                speaker == 'user' and label[1] in ('用户','使用者')
            ) or (speaker == 'assistant' and label[1].lower() in ('rin','助手')):
                body = body[label.end():]
        self.rows.append((self.n, speaker or '未知', body.strip('\n'), self.when))
        self.n = None
        self.end_depth = None

    def newline(self, force=False):
        if self.n and (force or (self.parts and not self.parts[-1].endswith('\n'))):
            self.parts.append('\n')

    def handle_starttag(self, tag, attrs):
        # HTML allows </p> to be omitted before another block.
        if not self.hidden and tag in self.blocks and self.stack and self.stack[-1]=='p':
            self.handle_endtag('p')
        if self._ignored(tag):
            self.hidden += 1
        if self.hidden:
            return
        a = dict(attrs)
        anchor = (a.get('data-message-id') or a.get('id') or a.get('name') or '').strip()
        if NUMBER.fullmatch(anchor) and (not anchor.isdigit() or a.get('data-message-id')):
            self._start_message(number(anchor),tag)
        if tag in self.blocks:
            self.stack.append(tag)
            self.newline()
        if self.n:
            if tag == 'time':
                self.time = []
            if not self.label_tag and {'speaker','role','author','sender'} & set((a.get('class') or '').split()):
                self.label_tag = tag
                self.name_parts = []
            self.speaker = self.speaker or a.get('data-speaker') or a.get('data-role') or ''
            if not self.speaker:
                for word in (a.get('class') or '').split():
                    if word.lower() in ('user','assistant','rin','用户'):
                        self.speaker = word
                        break
            if a.get('datetime') or a.get('data-time'):
                self.when = a.get('datetime') or a['data-time']
            if tag == 'br':
                self.newline(True)
            if tag == 'p' and self.parts and self.parts[-1] == '\n':
                self.newline(True)

    def handle_endtag(self, tag):
        if not self.hidden and len(self.stack)>=2 and self.stack[-1]=='p' and self.stack[-2]==tag:
            self.handle_endtag('p')
        if self.n and not self.hidden:
            if tag == 'time' and self.time is not None:
                self.when = self.when or ''.join(self.time).strip() or None
                self.time = None
            if tag == self.label_tag:
                self.speaker = ''.join(self.name_parts).strip().rstrip('：:') or self.speaker
                self.label_tag = None
        if self._ignored(tag):
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self.blocks and self.stack and self.stack[-1] == tag:
            if self.n and self.end_depth == len(self.stack):
                self.finish()
            self.newline()
            self.stack.pop()

    def handle_data(self, data):
        if self.hidden:
            return
        if self.n is None:
            if data.strip() and not self.decoration.intersection(self.stack):
                where = f"{mid(self.rows[-1][0])} 后" if self.rows else "首条消息前"
                raise ValueError(f"{where}有未归属正文，请核对消息边界")
            return
        if data.strip() or '\n' not in data:
            if self.time is not None:
                self.time.append(data)
            elif self.label_tag:
                self.name_parts.append(data)
            else:
                self.parts.append(data)


def parse(data, suffix, document=False):
    text = data.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if document:
        rows = [(1, '未知', text, None)]
    elif suffix.lower() in ('.html','.htm'):
        parser = Anchors()
        parser.feed(text)
        parser.close()
        parser.finish()
        rows = parser.rows
    else:
        rows = plain(text)
    last = 0
    if not rows:
        raise ValueError("未识别 HTML 消息锚点，请核对或转换为文本")
    for n, who, body, when in rows:
        if n <= last or not body.strip() or not who or len(who) > 48 or '\x00' in body:
            raise ValueError(f"{mid(n)} 为空、乱序、重复或格式异常，请核对源文件")
        last = n
    return rows


def gaps(numbers, through):
    prev = 0
    for n in [*numbers, through+1]:
        if n > prev + 1:
            yield mid(prev+1) if n == prev+2 else f"{mid(prev+1)}–{mid(n-1)}"
        prev = n
