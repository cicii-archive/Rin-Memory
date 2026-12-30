"""The service's L+ reader. Keep one previous user turn per live thread."""
import json
import re
import time

from .delivery import empty, render, _HEADER, _GAP
from .engine import Engine
from .approval import approved, allowed, excerpt
from .store import exportable

_SHORT_QUESTION = re.compile(
    r'^(?:那|后来|最后|最终|结果|到底).{0,7}(?:几[点天个份]|哪[天种个里]|什么|好了吗|还.{0,2}吗|怎么样|呢).{0,3}[？?]?$')


def combined(previous, current):
    value = json.dumps(dict(history_only=[dict(turn=-1, role="user", text=previous)],
                            current=dict(turn=0, role="user", text=current)),
                       separators=(",", ":"), ensure_ascii=False)
    return value if len(value) <= 2048 and exportable(value) else None


class LPlus(Engine):
    def _previous(self, project, sid, turn, text, policy):
        old = self.queries.get(sid, {})
        data = dict(text=text, epoch=policy["epoch"], prior=(), local_only=set())
        if old.get("turn") == turn-1 and old.get("epoch") == policy["epoch"]:
            rows = self.s.db.execute("""SELECT a.mid,a.via,EXISTS(SELECT 1 FROM history h
                WHERE h.sid=a.sid AND h.mid=a.mid AND h.visible) AS shown
                FROM active a WHERE a.sid=? AND hit=? ORDER BY score DESC,mid LIMIT 12""",
                                     (sid, turn-1))
            data.update(prior=list(rows), previous=old["text"], approved=old["remote"])
        return data

    def _eligible(self, p, sid, ctx, mode, external):
        if external and not (ctx.get("approved") and exportable(ctx["previous"])
                             and (not self.s.automatic or allowed(ctx["previous"], "previous"))):
            return
        for r in ctx["prior"]:
            source = self.s.get(p, r["mid"], mode=mode)
            root = self.s.get(p, r["via"], mode=mode)
            if (source and root and source["project"] == root["project"] == p
                    and self.s.db.execute("SELECT 1 FROM active WHERE sid=? AND mid=?",
                                          (sid, r["mid"])).fetchone()
                    and (not external or all(approved(self.s, x, "candidate")
                                              for x in (source, root)))):
                yield r

    def _activate(self, project, sid, turn, seeds, *, follow=False, late=False):
        super()._activate(project, sid, turn, seeds, follow=follow, late=late)
        ctx = self.queries.get(sid)
        state = self.s.session(project, sid)
        if not ctx or state["mode"] == "off" or state["turn"] != turn or self.closed:
            return
        for r in ctx["prior"]:
            if follow or r["mid"] in seeds or r["via"] in seeds:
                ctx["local_only"].discard(r["mid"])
        if (not ctx["prior"] or state["attempts"] or set(seeds)-{r["mid"] for r in ctx["prior"]}
                or not _SHORT_QUESTION.fullmatch(ctx["text"])):
            return
        rows = list(self._eligible(project, sid, ctx, state["mode"], False))
        anchors = self.s.lexical(project, ctx["previous"], self.budget.candidates,
                                 mode=state["mode"], exclude=sid)
        roots = {r["mid"] for r in rows if r["mid"] == r["via"] and r["mid"] in anchors}
        hidden = [r for r in rows if not r["shown"] and r["mid"] != r["via"] and r["via"] in roots]
        if len(roots) != 1 or len(hidden) != 1:
            return
        target, = hidden
        mid = target["mid"]
        if not self.s.db.execute("SELECT 1 FROM active WHERE sid=? AND mid=? AND hit=?",
                                 (sid, mid, turn)).fetchone():
            with self.s.write():
                self._put(sid, turn, mid, target["via"], .75, 1)
            ctx["local_only"].add(mid)
            self.signal.notify_all()

    def _pull(self, project, sid, entry, turn):
        result = super()._pull(project, sid, entry, turn)
        if entry != "user" or result["status"] != "running":
            return result
        ctx = self.queries.get(sid, {})
        run = self.runs.get(sid)
        if not (ctx.get("pending") or (run and run[0].turn == turn and self._current(run[0]))):
            return result
        proposal = dict(result, inform=True)
        size = len(render(proposal).encode())
        delta = size - len(render(result).encode())
        if size <= self.budget.bytes and self.s.session(project, sid)["spent"] + delta <= self.budget.turn_bytes:
            with self.s.write() as db:
                db.execute("UPDATE sessions SET spent=spent+? WHERE sid=?", (delta, sid))
            return proposal
        return result

    def _supplement(self, p, sid, state, ctx, limit):
        if not self.graph or not ctx["remote"] or state["attempts"] >= 2 or ctx.get("supplemented"):
            return None
        mode = state["mode"]
        seen = {r[0] for r in self.s.db.execute("SELECT mid FROM history WHERE sid=? AND visible", (sid,))}
        seen.update(ctx.get("offered", ()))
        seen.update(ctx["local_only"])
        def unexamined(mid):
            return mid not in ctx["local_only"] and bool(set(self.graph.related(p, mid, mode, 20))-seen)
        prior = [r["mid"] for r in self._eligible(p, sid, ctx, mode, True) if unexamined(r["mid"])]
        query = None
        if prior:
            previous = excerpt(ctx["previous"]) if self.s.automatic else ctx["previous"]
            query = combined(previous, ctx["question"])
        if query:
            return self._start(p, sid, prior, extra=query, limit=limit)
        if not state["attempts"]:
            seeds = [r[0] for r in self.s.db.execute(
                "SELECT mid FROM active WHERE sid=? AND hit=? ORDER BY score DESC", (sid, state["turn"]))
                     if unexamined(r[0])]
            return self._start(p, sid, seeds, supplement=True, limit=limit)

    def wait(self, project, sid):
        limit = time.monotonic() + min(self.wait_seconds, 19.9)
        with self.signal:
            state = self.s.session(project, sid)
            turn = state["turn"]
            if state["mode"] == "off" or not self.s.sources(project, state["mode"]):
                return empty("denied")
            if state["waited"]:
                return empty("already_waited")
            with self.s.write() as db:
                db.execute("UPDATE sessions SET waited=1 WHERE sid=?", (sid,))
            ctx = self.queries.get(sid)
            if not ctx or ctx["turn"] != turn:
                return empty()
            prior = {r["mid"] for r in ctx["prior"]}
            while not self.closed:
                state = self.s.session(project, sid)
                if self.queries.get(sid) is not ctx or state["mode"] == "off":
                    return empty("stale")
                if self.budget.turn_bytes-state["spent"] <= len((_HEADER+_GAP+"\n").encode()):
                    return empty("budget")
                result = self._pull(project, sid, "wait", turn)
                if result["items"] or result["status"] == "budget":
                    return result
                limit = min(limit, ctx.get("background_limit", limit))
                run = self.runs.get(sid)
                live = run and run[1] == "running" and self._current(run[0]) and (
                    run[0].turn == turn or prior.intersection(run[0].roots))
                if live:
                    limit = min(limit, run[2])
                remaining = limit-time.monotonic()
                if remaining <= 0:
                    return empty("timeout")
                if not live and not ctx["pending"]:
                    if run and run[0].turn == turn and run[1] in ("timeout", "unavailable"):
                        return empty(run[1])
                    if self._supplement(project, sid, state, ctx, limit):
                        continue
                    return empty("unavailable" if ctx["semantic_failed"] else "empty")
                self.signal.wait(remaining)
            return empty("cancelled")
