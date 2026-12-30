"""Small inverted index for literal seeds. No model, corpus scan or file access."""
from collections import defaultdict
import math
import re

from .schema import normalize_cue

_WORD = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*|[\u3400-\u9fff]+|[^\W\d_]+")
# Common question fragments contribute no literal evidence on their own.
_GLUE = frozenset("什么 怎么 哪个 有没有 现在 这个 项目 代号 交付 要求 最新 知道 帮我 我们 了吗 还是 之前 记得 需要 那个 告诉 问题".split())


def terms(text: str) -> list[str]:
    found = {}
    for word in _WORD.findall(normalize_cue(text)):
        if "\u3400" <= word[0] <= "\u9fff":
            for i in range(len(word) - 1):
                pair = word[i:i+2]
                if pair not in _GLUE:
                    found[pair] = None
        elif len(word) > 1:
            found[word[:96]] = None
    return list(found)


def identifiers(words):
    return {t for t in words if t.isascii() and any(c.isdigit() for c in t)
            and any(c.isalpha() for c in t)}


def targeted(text, words):
    """Preserve sparse matches when a name, code or earlier decision is explicitly requested."""
    return any(t.isascii() and len(t)>=3 for t in words) or bool(re.search(
        r"记得|上次|当初|说过|之前|后来|原先|约定|进展|做到哪|历史|回忆",text))


def conflicts(requested, body):
    """A near-identical serial number cannot stand in for the requested one."""
    if not requested:
        return False
    found = identifiers(terms(body))
    if not found or found & requested:
        return False
    families = {re.sub("[0-9]+","#",key) for key in requested}
    return any(re.sub("[0-9]+","#",other) in families for other in found)


def literal(db, projects, question, limit, exclude=None):
    """Bound postings per term. Include both ends for frequent terms."""
    words = terms(question)
    if len(words) > 40:
        words = words[:20] + words[-20:]
    hits = defaultdict(float)
    counts = defaultdict(int)
    codes = identifiers(words)
    exact = set()
    for project in projects:
        for term in words:
            sql = """SELECT rid FROM terms WHERE project=? AND term=? ORDER BY rid """
            cap = max(64, limit * 3)
            args = (project, term)
            rows = list(db.execute(sql + "DESC LIMIT ?", (*args, cap)))
            if len(rows) == cap:
                rows.extend(db.execute(sql + "ASC LIMIT ?", (*args, limit)))
            weight = (2.0 if term.isascii() else 1.0) / math.log2(2 + len(rows))
            for rid in {r[0] for r in rows}:
                hits[rid] += weight
                counts[rid] += 1
                if term in codes:
                    exact.add(rid)
    candidates = []
    # A pair of adjacent Chinese bigrams can be just the same object in a
    # completely different request. Keep short questions and targeted lookups.
    minimum = 1 if targeted(question,words) else min(3,1+len(words)//4)
    for rid in sorted(hits, key=lambda r: (-hits[r], -r)):
        row = db.execute("SELECT mid,sid,project FROM messages WHERE rid=?", (rid,)).fetchone()
        if row is None or row["sid"] == exclude:
            continue
        if rid not in exact:
            if counts[rid]<minimum or (len(words)>2 and counts[rid]==1 and hits[rid]<.24):
                continue
            if candidates and hits[rid]<candidates[0][1]*.7:
                continue
        candidates.append((row["mid"], hits[rid], row["project"] == projects[0], rid))
        if len(candidates) >= limit * 3:
            break
    candidates.sort(key=lambda it: it[1:], reverse=True)
    return {mid: score for mid, score, _, _ in candidates[:limit]}
