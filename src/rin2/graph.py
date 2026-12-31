"""Replaceable episode indexes. Remote responses never become evidence."""
from dataclasses import dataclass
import threading
import time

from .deepseek import Offline, VERSION
from .approval import approved, excerpt
from .index import terms, identifiers
from .sampling import Sample, ms
from .schema import normalize_cue, validate_graph, validate_step
from .store import exportable, placeholders


# Only exact, fixed diagnostics may enter samples. Never persist arbitrary
# exception strings (which can contain model output or source text).
_GRAPH_ERRORS = frozenset({
    "graph must be an object", "invalid graph keys", "ordered_ids must be a list",
    "invalid ordered id", "duplicate ordered id", "context must be a set",
    "invalid context id", "events must be a list", "too many events",
    "event must be an object", "invalid event keys", "invalid source_ids",
    "invalid source id", "duplicate source id", "unknown source id",
    "source ids out of order", "event lacks non-context source",
    "invalid cues", "invalid cue", "invalid cue length", "invalid cue text",
    "duplicate or empty normalized cue", "invalid tag", "invalid tag length",
    "invalid tag text", "duplicate event", "unsafe index field", "section exceeds remote budget",
    "invalid output", "incomplete output", "response limit", "payload limit",
    "deadline", "no configured key", "official API or credential unavailable",
})


def _failure_reason(error):
    if len(error.args) == 1 and type(error.args[0]) is str and error.args[0] in _GRAPH_ERRORS:
        return error.args[0]
    return "remote error" if isinstance(error, Offline) else "other value error"


def wire(row, name):
    return {"id": name, "speaker": "user" if row["phase"] == "user" else "assistant",
            "time": row["stamp"], "text": row["body"]}


@dataclass(frozen=True)
class Section:
    seg: int
    project: str
    epoch: int
    revision: int
    sources: tuple
    context: bool

    def records(self):
        result = []
        for i,row in enumerate(self.sources):
            item = dict(wire(row,f"m{i}"),context=(self.context and i==0))
            if i and row["pos"]!=self.sources[i-1]["pos"]+1:
                item["gap_before"] = True
            result.append(item)
        return result


class GraphIndex:
    max_chars = 8192
    audit = None
    recorder = None
    blocked = staticmethod(lambda: False)
    offline = staticmethod(lambda sid: False)

    def __init__(self, store, client):
        self.store = store
        self.client = client
        self.build_lock = threading.Lock()

    def prepare(self, seg=None):
        if self.blocked():
            return None
        s = self.store
        with s.lock:
            sql = """SELECT g.*,p.epoch,p.project FROM segments g JOIN sessions u USING(sid)
                     JOIN projects p USING(project) WHERE g.cause IS NOT NULL AND p.recall AND p.remote
                     AND (g.size<=? OR (? AND g.first_pos=g.last_pos))
                     AND EXISTS(SELECT 1 FROM messages m WHERE m.seg=g.seg AND m.external)"""
            # Automatic capture isolates oversized messages in singleton sections.
            # Only their checked excerpts leave the machine.
            params = (self.max_chars, s.automatic)
            rows = (s.db.execute(sql + " AND g.ready=0 ORDER BY g.seg", params)
                    if seg is None else s.db.execute(sql + " AND g.seg=?", (*params, seg)))
            for row in rows:
                if self.offline(row["sid"]):
                    continue
                records = [r for r in s.db.execute(
                    "SELECT * FROM messages WHERE seg=? AND external ORDER BY pos", (row["seg"],))
                           if approved(s, r, "graph")]
                if records:
                    break
            else:
                return None
            first = records[0]
            # A restricted or missing predecessor is a gap, never jump over it.
            extra = None
            if len(first["body"]) <= 48 and first["pos"] == row["first_pos"]:
                extra = s.neighbor(row["project"], first["mid"], -1)
                if (extra and approved(s, extra, "graph") and len(extra["body"]) + row["size"] <= self.max_chars):
                    records.insert(0, extra)
                else:
                    extra = None
            sources = [dict(r) for r in records]
            if s.automatic:
                for source in sources:
                    source["body"] = excerpt(source["body"])
            return Section(row["seg"], row["project"], row["epoch"], row["revision"],
                           tuple(sources), bool(extra))

    def commit(self, section, answer):
        ids = {f"m{i}": r["mid"] for i, r in enumerate(section.sources)}
        events = validate_graph(answer, list(ids), context={"m0"} if section.context else set())
        if any(not exportable(t) for ev in events for t in [ev["tag"], *ev["cues"]]):
            raise ValueError("unsafe index field")
        with self.store.write() as db:
            if section != self.prepare(section.seg):
                return False
            db.execute("DELETE FROM events WHERE seg=?", (section.seg,))
            for ev in events:
                eid = db.execute("INSERT INTO events(seg,tag) VALUES(?,?)",
                                 (section.seg, ev["tag"])).lastrowid
                db.executemany("INSERT INTO links VALUES(?,?)",
                               ((eid, ids[k]) for k in ev["source_ids"]))
                db.executemany("INSERT INTO cues VALUES(?,?,?)",
                               ((eid, normalize_cue(t), t) for t in ev["cues"]))
            db.execute("UPDATE segments SET prompt=?,ready=1,revision=revision+1 WHERE seg=?",
                       (VERSION, section.seg))
            return True

    def build(self, seg=None):
        with self.build_lock:
            section = self.prepare(seg)
            if section is None:
                return False
            over_budget = sum(len(r["body"]) for r in section.sources) > self.max_chars
            if not over_budget and section != self.prepare(section.seg):
                return False
            started = time.monotonic()
            committed = False
            reason = "other error"
            try:
                if over_budget:
                    raise ValueError("section exceeds remote budget")
                response = self.client.build(section.records())
                committed = self.commit(section, response)
                reason = None if committed else "section changed or unavailable"
            except (ValueError, Offline) as error:
                reason = _failure_reason(error)
                raise
            finally:
                if self.recorder:
                    mids = [r["mid"] for r in section.sources]
                    Sample(self.recorder, mids[-1], section.epoch, None, started).emit(
                        "graph", version=VERSION, sources=mids, committed=committed,
                        failure_reason=reason, attempted=not over_budget,
                        tokens=None if over_budget else getattr(getattr(self.client, "last_call", None), "tokens", None))
            if self.audit:
                self.audit(kind="graph", seg=section.seg, ids=[r["mid"] for r in section.sources], ok=committed)
            return committed

    def related(self, project, mid, mode, cap):
        """One step from a source through its labels/cues, plus true neighbors."""
        s = self.store
        with s.lock:
            scope = [p for p in s.sources(project, mode) if s.policy(p)["remote"]]
            item = s.get(project, mid, mode=mode)
            if not item or item["project"] not in scope or not approved(s, item, "candidate"):
                return {}
            result = {mid: []}
            for direction in (-1, 1):
                other = s.neighbor(project, mid, direction, mode=mode)
                if other and other["external"]:
                    result[other["mid"]] = []
            q = f"""WITH source AS (SELECT event FROM links WHERE mid=?),
              routes AS (SELECT event,0 AS dist FROM source UNION
                SELECT b.event,1 FROM cues a JOIN cues b ON a.term=b.term
                WHERE a.event IN source)
              SELECT l.mid,e.tag FROM routes r JOIN events e USING(event)
              JOIN links l USING(event) JOIN messages m ON m.mid=l.mid
              WHERE m.project IN ({placeholders(scope)}) AND m.external
              ORDER BY r.dist,m.rid DESC LIMIT ?"""
            for other, tag in s.db.execute(q, (mid, *scope, cap * 3)):
                tags = result.setdefault(other, [])
                if tag not in tags and len(tags) < 3:
                    tags.append(tag)
                if len(result) >= cap:
                    break
            # The same code may occur as "SLIP649" and "签收单 SLIP649".
            # Resolve that exact token at query time, never merge the stored cues.
            codes = sorted(identifiers(terms(item["body"])))[:12]
            if codes and len(result) < cap:
                extra = f"""SELECT DISTINCT m.mid FROM terms t JOIN messages m USING(rid)
                    JOIN links l ON l.mid=m.mid WHERE t.project IN ({placeholders(scope)})
                    AND t.term IN ({placeholders(codes)}) AND m.external ORDER BY m.rid DESC LIMIT ?"""
                for other, in s.db.execute(extra, (*scope, *codes, cap)):
                    result.setdefault(other, [])
                    if len(result) >= cap:
                        break
            return result

    def walk(self, project, mode, question, seeds, valid, publish, *, deadline, hops=3, offered_ids=None,
             report=None):
        """A hop only names IDs in the offered snapshot. Discard on revocation."""
        s = self.store
        if not exportable(question) or len(question) > 2048 or not s.policy(project)["remote"]:
            return "unavailable"
        frontier = {mid: mid for mid in seeds}
        expanded, sent = set(), set()
        bridges = {}
        for hop in range(hops):
            if self.blocked() or not valid():
                return "cancelled"
            if time.monotonic() >= deadline:
                return "timeout"
            choices = {}
            with s.lock:
                for mid, root in frontier.items():
                    if mid in expanded:
                        continue
                    expanded.add(mid)
                    for other, tags in self.related(project, mid, mode, 20).items():
                        if other not in choices and len(choices) < 20:
                            choices[other] = (root, tags)
                offered, records = {}, []
                remaining = 6500
                for mid, (root, tags) in choices.items():
                    row = s.get(project, mid, mode=mode)
                    if not row or self.offline(row["sid"]) or not approved(s, row, "candidate"):
                        continue
                    if s.automatic:
                        tags = []  # Never echo untrusted, generated free text.
                    record = wire(row, f"m{len(records)}")
                    if s.automatic:
                        record["text"] = excerpt(record["text"])
                    if len(record["text"]) > remaining:
                        continue
                    remaining -= len(record["text"])
                    offered[record["id"]] = (mid, root)
                    records.append(dict(record, tags=tags, expanded=mid in expanded))
            if not valid():
                return "cancelled"
            if not offered or (sent and all(mid in sent or mid in seeds for mid,_ in offered.values())):
                if bridges and not publish(bridges):
                    return "cancelled"
                return "done" if sent else "unavailable"
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                return "timeout"
            if self.blocked() or (offered_ids and not offered_ids([mid for mid, _ in offered.values()])):
                return "cancelled"
            started = time.monotonic()
            select = more = None
            try:
                response = self.client.step(question, records, timeout=min(timeout, 25))
                select, more = validate_step(response, set(offered))
            finally:
                if report:
                    report(hop=hop+1, elapsed_ms=ms(started), offered=list(offered.values()),
                           valid_response=select is not None,
                           selected=[offered[k][0] for k in select or ()],
                           expand=[offered[k][0] for k in more or ()],
                           tokens=getattr(getattr(self.client, "last_call", None), "tokens", None))
            if self.audit:
                self.audit(kind="step", hop=hop+1, roots=seeds, expanded=list(expanded),
                           offered=[m for m,_ in offered.values()], selected=[offered[k][0] for k in select],
                           more=[offered[k][0] for k in more])
            if time.monotonic() >= deadline:
                return "timeout"
            if self.blocked() or not valid():
                return "cancelled"
            batch = {offered[k][0]: offered[k][1] for k in select if offered[k][0] not in sent}
            if len(batch) + len(sent) > 20:
                batch = dict(list(batch.items())[:20-len(sent)])
            sent.update(batch)
            frontier = {offered[k][0]: offered[k][1] for k in more if offered[k][0] not in expanded}
            # A selected source which the model is still pursuing is a link, not
            # a completed result. Submit those links together with the next finding.
            if frontier and hop+1<hops and len(sent)<20:
                for mid in frontier:
                    if mid in batch:
                        bridges[mid] = batch.pop(mid)
            if any(mid not in seeds for mid in batch) or not frontier or hop+1==hops or len(sent)>=20:
                batch = {**bridges, **batch}
                bridges.clear()
            if batch and not publish(batch):
                return "cancelled"
            if not frontier or len(sent) >= 20:
                return "done"
        return "budget"
