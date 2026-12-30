"""Shared text checks for selective entries, handoffs and raw transcripts."""
import re


SECRET = re.compile(r'(?i)\b(?:sk-[a-z0-9_-]{12,}|bearer\s+\S{8,}|'
                    r'-----BEGIN [A-Z ]*PRIVATE KEY)|(?:密码|口令|验证码|密钥|api[_ -]?key|password|access_token)'
                    r'\s*(?:是|为|[=:：]|\s)\s*[^\s，。]{4,}|-----BEGIN .*PRIVATE KEY')
PRIVATE = re.compile(r'病历|就诊|诊断书|身份证|银行卡|工资|住址|私人电话|手机号|隐私|亲密|'
                     r'(?<!\d)1[3-9]\d{9}(?!\d)|(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+|'
                     r'(?i:[A-Z]:[\\/]|https?://\S+\?\S+|验证码|密码|密钥|私密)')
VETO = re.compile(
    r'拒记|跳过(?:本轮|这轮)?(?:记录|归档)|'
    r'(?:不要|禁止|不许|不准|(?<!识)别|请勿|暂停)(?:再)?(?:自动)?'
    r'(?:记(?!得)|入库|存档|归档|保存|写入|写库|写进日记|存(?!在|储器))|'
    # Also recognize verb-final Chinese requests and English chat-specific vetoes.
    r"(?:不要|不用|不许|不准|禁止|请勿|(?<!识)别|勿)\s*(?:再)?(?:自动|帮我)?\s*(?:把|将)\s*"
    r"(?:(?:我们|我)(?:刚才|刚刚)?(?:(?:说|发)的|的)|刚才的?|刚刚的?)?"
    r"(?:[这那本该](?:一)?[句段条次轮个份]?|它)?(?:话|聊天记录|消息|内容|对话|聊天|谈话|信息|发言|事情|事|交流|记录)?"
    r"\s*(?:永久|长期|自动)?(?:记(?!得)|保存|存入|存下|存档|归档|入库|写[入进](?:长期)?记忆)|"
    r"(?i:(?<![a-z])(?<!\bi )(?<!\bwe )(?:do\s+not|don['’]t|never)\s+"
    r"(?:save|store|record|log|archive|retain|memorize|remember)\s+"
    r"(?:(?:(?:this|that|the|our|my|these|those)\s+)?"
    r"(?:messages?|chats?|conversations?|turns?|replies|reply|discussion|prompts?|texts?)\b|"
    r"what\s+(?:i|we)\s+(?:just\s+)?(?:said|wrote|sent)\b|"
    r"(?:any of )?(?:this|that|it)\b(?:(?!\s+[a-z])|\s+(?:in|to)\s+(?:your\s+)?memory\b)))"
)


_POLICY_TERM = re.compile(r'隐私(?=风险|保护|规则|设置|政策|安全|过滤|检查|边界|合规|限制|控制|问题|策略)')


def needs_confirmation(text):
    """Local entries only. Keep the original strict filter for recall and embedding."""
    return bool(PRIVATE.search(_POLICY_TERM.sub('政策', text)))


def check_privacy(privacy, text, confirmed):
    """Shared fallback checks. The assistant must assess context before calling."""
    if privacy not in ('ordinary','sensitive'):
        raise ValueError('尚未完成隐私判断，未保存')
    if VETO.search(text):
        raise ValueError('片段含拒绝记录的表述，未保存')
    if SECRET.search(text):
        raise ValueError('检测到疑似凭据，未保存')
    if privacy=='sensitive' or needs_confirmation(text):
        if privacy!='sensitive' or not confirmed:
            raise ValueError('涉及敏感内容，请先征得用户对本条的同意，未保存')
