"""Local, bounded excerpts. Neighbor selection never asserts what an answer means."""
import re


def excerpt(text: str, query: str, budget: int, width: int = 45) -> str:
    """Keep the hit when shrinking a sentence window to a UTF-8 byte budget."""
    def size(value):
        return len(value.encode('utf8'))

    def prefix(value, room):
        return value.encode('utf8')[:max(0,room)].decode('utf8','ignore')

    if budget<=0:
        return ''
    s = text.replace('\r',' ').replace('\n',' ')
    q = query.replace('\r',' ').replace('\n',' ')
    n = len(s)
    if n<=width and size(s)<=budget:
        return s
    p = s.find(q) if q else -1
    if p<0:
        return prefix(s[:width],budget-3)+'…' if budget>=3 else prefix(s[:width],budget)
    end = p+len(q)
    width = max(width,len(q))
    if size(q)>budget:
        return prefix(q,budget-3)+'…' if budget>=3 else prefix(q,budget)

    # Preserve the start of a nearby sentence (often the date), leaving room
    # after the keyword for an answer. Prefer complete short messages.
    marks = '。！？!?；;'
    lo,hi = max(0,p-width),min(n,end+width)
    start = max([lo]+[s.rfind(ch,lo,p)+1 for ch in marks])
    stop = min([n]+[i+1 for ch in marks if (i:=s.find(ch,end,hi))>=0])
    spare = width-len(q)
    a = max(start,p-spare//2)
    if p-start<=spare-min(12,spare//3) or stop-start<=width:
        a = start
    a = min(a,max(0,n-width))
    b = min(n,a+width)
    room = budget-size(s[a:b])-(3 if a else 0)-(3 if b<n else 0)
    while room<0 and (a<p or b>end):
        if p-a>=b-end and a<p:
            room += size(s[a])-(3 if a==0 else 0)
            a += 1
        else:
            room += size(s[b-1])-(3 if b==n else 0)
            b -= 1
    left = '…' if a and room>=0 else ''
    right = '…' if b<n and (room>=0 or size(q)+3<=budget) else ''
    return left+s[a:b]+right


def neighbor_offsets(text: str, mode: str) -> tuple[int, ...]:
    if mode == 'before':
        return (-1,)
    if mode == 'after':
        return (1,)
    if mode == 'both':
        return (-1,1)
    if mode != 'auto':
        raise ValueError('未知的上下文方向')

    s = text.strip().rstrip('”’」』】）》')
    if not s:
        return ()
    if s.endswith(('?', '？', '吗', '对吧')) or re.search(
            r'(?:请|麻烦)(?:你)?(?:确认|核对|选择|回复)(?:一下)?[。！! ]*$',s):
        return (1,)
    if len(s)>160:
        return ()
    markers = re.findall(r'(?:^|[\s，,；;。?？])([A-Da-d])\s*(?:[.、．:：)）]|是)',s)
    if len(set(m.upper() for m in markers))>=2:
        return (1,)
    compact = re.sub(r'[\s，,。.!！:：~～…“”‘’]', '', s)
    if re.fullmatch(r'(?:好|好的|行|可以|对|是的|同意|确定|算了|不用|收到|OK|没问题)'
                    r'(?:吧|了|啊)?',compact,re.I):
        return (-1,)
    if re.fullmatch(r'(?:对|好|行|可以|嗯|是的)?(?:那就|就|我)?(?:选|要|用|选择)?'
                    r'(?:第?[一二三四五六七八九十\d]+(?:个|项|种|号)|[A-D]|这个|那个|这样|'
                    r'前者|后者|按你说的办)(?:吧|了|就行|就好)?',compact,re.I):
        return (-1,)
    return ()


def adjacent_excerpt(text, budget):
    # If the end of a reply would be lost, center on a short quoted value.
    # Keep the surrounding words and omission marks, never invent a summary.
    quote = re.search(r'“[^”\n]{1,20}”|「[^」\n]{1,20}」|"[^"\n]{1,20}"',text[:160])
    focus = quote[0] if quote and len(quote[0].encode('utf8'))+12<=budget else ''
    return excerpt(text,focus,budget)
