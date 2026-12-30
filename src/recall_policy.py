"""Conservative Chinese routing for an already selected task. No storage or IO."""
import re

from privacy import PRIVATE, SECRET, VETO


DENY = re.compile(
    r'(?:别|不(?:要|准|用|必|需(?:要)?|查|翻|读|调用|想|参考|使用|检索)|禁止|无需|停止|跳过|请勿|勿|不许)'
    r'[^，。！？,!?\n]{0,12}(?:回忆|联想|记忆|旧事|历史|原文|日记|档案|旧记录|记录|以前|过去|之前|上次|往事|聊天记录|老规矩|旧约定|沿用|照旧|旧版)'
    r'|(?:别|不要|不用|无需|禁止)(?:再)?(?:查|搜|翻|回忆)(?:了|啦|[，。！？,!?\s]|$)'
    r'|(?:只|仅)(?:需要|要)?(?:按|看|用|根据|依照|基于|参考)(?:我)?(?:本条|这条|本轮|当前|这次|下面|以下|眼前|所给)')
CONTINUE = re.compile(
    r'^[嗯好行那，,]*(?:测试?完了|测好了|接着做|继续吧|继续做|接着来|继续上次|接着上次)(?:[吧啦哟，,.！!。\s]|$)'
    r'|(?:(?<![a-z])(?:work|codex)(?![a-z])|另一端|那边|那头|上次项目).{0,14}(?:进展|进度|测完|结果|做到哪|接续)'
    r'|(?:接着|继续).{0,10}(?:项目|进度|任务|工作|交接)|(?:上次|我们)做到哪|(?:查看|上次的|最近的)交接',re.I)
SCORE = re.compile(r'^(?:现在|目前)?(?:比分|几比几)|(?:咱俩|我们|我俩|你和我|我和你).{0,8}(?:比分|几比几|谁领先|谁赢了几)|(?:比分|几比几).{0,5}(?:咱俩|我们)')
QUOTE = re.compile(r'原话|当时怎么说的|说的原文|(?:我|你|上次|当时|之前|那次).{0,12}(?:说过的原句|逐字引用|一字不差)')
PAST = re.compile(
    r'(?:还|你|可曾|我不)记得|记不记得|回忆一下|翻翻日记|老规矩|照旧|照例|如约|'
    r'(?:按照?|照着?|用|遵守|根据|继续|接着).{0,10}(?:以前|之前|上次|昨天|约定|惯例|原先|以往|往常|原来|旧的|平时|老样子)|'
    r'(?:我们|我俩|咱俩|咱们).{0,6}(?:以前|之前|一起.{0,8}过|上回|那时|当初)|'
    r'(?:我们|咱们|你|我).{0,8}(?:约定|决定过|定过|说过|提过|聊过|选过|答应过|习惯|喜欢用|偏好)|'
    r'(?:以前|最初|上次|那次|那回|那天|当初|当时|之前|原先|曾经|后来|上回|昨天).{0,38}'
    r'(?:我|你|咱|一起|说|聊|商量|定的|做过|选|决定|约好|约定|习惯|去过|来着)|'
    r'(?:上次|那次|那回|上回|最初|当初|最早|起初|一开始).{0,35}(?:吗|呢|[?？]|什么|哪|如何)|'
    r'来着|(?:最初|现在|目前|当前|最后).{0,12}(?:约定|分工|定的|决定|生效)|最近一次我们')
ACTION = re.compile(
    r'(?:帮我|替我|给我|请你|麻烦你|这期|本期|开始做|准备|安排|照常|沿用|制作|整理|'
    r'生成|实现|改一下|做一下|写一|拟一|发一|设计|打包|交付|导出|排版|处理|提交|更新|选型|修复|做个|做一)')


def blocked(text):
    return any(rule.search(text) for rule in (DENY, PRIVATE, SECRET, VETO))


def route(text, *, dependent=False, covered=False):
    s = text.strip()
    if not s or covered or len(s)>256 or blocked(s):
        return 'skip'
    if SCORE.search(s) and not re.search(r'篮球|足球|网球|乒乓|球队|联赛|世界杯|比赛规则|怎么算|是什么意思',s):
        return 'score'
    if QUOTE.search(s):
        return 'quote'
    if CONTINUE.search(s):
        return 'resume'
    if dependent or PAST.search(s):
        return 'recall'
    if re.search(r'(?:解释|科普|讲解|翻译|改写下面|计算一下|介绍一下|是什么意思|的定义)',s):
        return 'skip'
    if ACTION.search(s):
        return 'probe'
    return 'skip'


# Only derive literal anchors from the task itself. The assistant may supply a
# better short clue when a fragment has no distinguishing words.
FILLER = re.compile(
    r'[\s，。？！、：；,.?!;:“”「」《》]+|(?:我|你|咱)们?|还记得|记不记得|回忆一下|帮忙|帮|'
    r'上次|上回|那次|那天|那回|曾经|之前|当时|最初|当初|一起|后来|最早|现在|目前|'
    r'约定|决定|说过|提过|聊过|选了|去过|说的|原话|原句|来着|是|的|了|吗|呢|吧|'
    r'什么时候|什么|怎么|哪个|哪些|多少|哪里|哪天|哪种|在哪|如何|有没有|按(?:照)?|查一下|'
    r'照旧|老规矩|继续|接着|来做|那个|那件事|这件事')


def clue(text):
    quoted = re.search(r'[“「《"]([^”」》"]{2,24})[”」》"]',text)
    if quoted:
        return quoted[1].strip()
    parts = [s for s in FILLER.split(text) if 2<=len(s)<=24 and
             s not in ('记得','事情','这个','那个','有个','一下','继续','用户','方案','内容','执行')]
    return max(parts,key=len,default='')
