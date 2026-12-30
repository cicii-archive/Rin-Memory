"""Automatic disclosure for authenticated visible messages only."""
from hashlib import sha256
import json
import re
import unicodedata

from .store import control_text, exportable, source_id

# The host establishes provenance. These are additional vetoes, never a way
# to infer permission from text. Drop the whole source if it may mix scopes.
_CONTROL = re.compile(
    r"仅供本地|(?:只|仅).{0,6}本地|不要记录|拒查|不联网|不出本机|不出本地|"
    r"(?:不|别|勿|禁止|拒绝|避免|暂停|关闭|停用|取消|限制|撤销).{0,12}"
    r"(?:外发|发出|发给|发送|交给|传给|传到|外传|外泄|转发|出网|上传|联网|云端|远端|"
    r"外部|分享|泄露|公开|保存|存档|归档|记录|deepseek|第三方|调用模型|发往|发到|传出)|"
    r"仅限你我|只给你看|留在本机|私下说|就咱俩知道|只在这里|keep.{0,12}(?:private|local)|"
    r"offline|localonly|(?:donot|don't|never|no).{0,12}(?:send|share|upload|export|disclose|store|record|network)",
    re.I)
_MAIL_POLICY = re.compile(r"邮箱过滤(?:规则|策略|机制)|示例邮箱(?:仍然?|已)?被(?:过滤|拦截)")
_RESTRICTED = re.compile(
    r"附件|工具(?:调用|返回|日志|输出)|内部(?:推理|信息|指令)|思维链|系统提示词|"
    r"聊天记录|转发自|原始日志|命令输出|终端输出|filesmentionedbytheuser|"
    r"beginprivate|traceback|<[/!?a-z_]|<<<|```|~~~|\[\[|"
    r"tool[_-]?(?:call|result|output)|function[_-]?call|environment_context|"
    r"-----begin|attachment|chainofthought|developerinstructions|"
    r"(?:system|developer|tool|assistant|user|stdout|stderr|output|input|role|content|"
    r"authorization|cookie|endpoint|token|secret|password|passwd|api[_-]?key)[:=]|"
    r"api[_-]?key|access[_-]?token|secret[_-]?key|bearer|privatekey|sk[-_]|gh[pousr]_|"
    r"凭据|私钥|口令|令牌|账号|账户|登录码|授权码|助记词|验证码|密码|密钥|"
    r"passphrase|password|passwd|auth[_-]?token|session[_-]?id|"
    r"\d{7,}|(?:\d[().-]*){10}|(?:\d{1,3}\.){3}\d{1,3}|"
    r"/[^/]{1,80}/|[a-z]:[\\/]|[\\]{2}|://|@|"
    r"家住|住在|搬到|地址|门牌|单元楼|小区|学校地址|家庭情况|本名|姓名|真名|联系方式|"
    r"电话|微信号|证件|护照|身份证|银行卡|病情|病历|诊断|确诊|就医|住院|服药|"
    r"患有|得了.{0,6}(?:癌|病|症)|抑郁症|病假|离婚|出轨|怀孕|去世|"
    r"工资|收入|薪资|欠款|病史|病人|患者|同事|同学|邻居|亲戚|朋友|客户|"
    r"我(?:爸|妈|姐|哥|弟|妹|儿子|女儿|家人|对象)|(?:路|街|巷)\d+号|"
    r"他家|她家|他们家|他叫|她叫|私聊|私信|第三方|秘密|保密|机密|"
    r"phone(?:number)?[:=]|livesat|homeaddress|ssn|confidential|medicalrecord",
    re.I)


def allowed(text, purpose, *, phase="user"):
    if phase not in ("user", "commentary", "final") or (phase != "user" and purpose not in ("graph", "candidate")):
        return False
    if purpose not in ("graph", "candidate", "question", "previous") or not exportable(text, phase=phase):
        return False
    # Inspect the entire message before excerpting, including any hidden suffix.
    normalized = unicodedata.normalize("NFKC", text)
    if any(unicodedata.category(c) in ("Cf", "Cc") and c not in "\r\n\t\u200d" for c in normalized):
        return False
    if re.search(r"[A-Za-z0-9_+/=-]{32,}", normalized):
        return False
    compact = re.sub(r"[\s\u200d]+", "", normalized)
    return bool(compact and exportable(compact, phase=phase)
                and not _CONTROL.search(control_text(compact, phase))
                and not _RESTRICTED.search(compact)
                and "邮箱" not in _MAIL_POLICY.sub(" ", compact))


def excerpt(text):
    """Bound an already checked message without joining disjoint quotes silently."""
    if len(text) <= 768:
        return text
    return text[:360] + "\n[…中间省略…]\n" + text[-390:]


def digest(project, sid, turn, pos, phase, stamp, body, epoch, purpose):
    fields = [project, sid, turn, pos, phase, stamp, body, epoch, purpose]
    return sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def reply_allowed(store, project, sid, pos, turn):
    # A reply may repeat its parent. Recheck the parent after deletion or revocation.
    parent = store.db.execute("""SELECT * FROM messages WHERE sid=? AND pos<?
                                 AND phase='user' ORDER BY pos DESC LIMIT 1""",
                              (sid, pos)).fetchone()
    return bool(parent and parent["project"] == project and parent["turn"] == turn
                and approved(store, parent, "graph"))


def approved(store, row, purpose):
    if not row["external"] or not exportable(row["body"], phase=row["phase"]):
        return False
    policy = store.policy(row["project"])
    if not policy["remote"] or not policy["recall"]:
        return False
    if not store.automatic:
        return True
    if (not allowed(row["body"], purpose, phase=row["phase"])
            or row["mid"] != source_id(row["project"], row["sid"], row["pos"])):
        return False
    if row["phase"] != "user" and not reply_allowed(
            store, row["project"], row["sid"], row["pos"], row["turn"]):
        return False
    expected = digest(*(row[k] for k in ("project","sid","turn","pos","phase","stamp","body")),
                      policy["epoch"], purpose)
    return bool(store.db.execute("SELECT 1 FROM approvals WHERE mid=? AND purpose=? AND digest=?",
                                 (row["mid"], purpose, expected)).fetchone())
