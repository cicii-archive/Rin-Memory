"""One orchestration path for Codex hooks and local acceptance callers."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
import re
import threading
import time

from .deepseek import Offline
from .approval import approved, allowed, excerpt
from .delivery import Budget, Delivery, empty
from .graph import GraphIndex
from .index import conflicts, identifiers, targeted, terms
from .ollama import Unavailable
from .sampling import ms, visit
from .store import Denied, Store, exportable, label, safe_text
from .vectors import Matches, VectorIndex
from .workers import IndexWorkers

_SKIP = re.compile(
    r"(?:不(?:要|用|许|准|能|得|可)?|别|请勿|禁止|拒绝)(?:再|去|主动|自动|帮我|使用工具|\s)*"
    r"(?:查|搜|检索|调取|回忆|召回|(?:看|读|读取|翻|参考|使用|调用|用)"
    r"(?:我的|以前的|以往|之前的|过往|已有|二代|原生|旧)?(?:记忆|历史|往事|对话记录|聊天记录))|拒查|"
    r"(?:仅|只)(?:按|看|基于|根据|使用|用|参考|限于?|结合|考虑)?"
    r"(?:本轮|这轮|这一轮|本条|本次对话|这次对话|本会话|当前(?!项目|工作区|仓库)|这条消息)|"
    r"(?:关闭|暂停|禁用)(?:二代)?记忆"
)
_LOCAL = re.compile(
    r"(?:仅|只|限)(?:限于?|能|允许)?(?:查(?:询)?|用|使用|看|在|从|按|基于|根据|读取|检索|搜索|参考|召回|回忆)?"
    r"(?:本|当前|这个|该)(?:项目|工作区|仓库)|(?:不(?:要|许|能|可|准|得)?|别|禁止|请勿)跨(?:项目|工作区|仓库)|"
    r"(?:只|仅)(?:在)?这里(?:查|搜|检索)"
)
_SHORT = re.compile(r"^(?:好[的呀]?|你好|嗨|哈+|谢谢|晚安|早上好|收到)[!！。~\s]*$", re.I)
_FOLLOW = re.compile(
    r"(?:那?(?:然后|后来|最后|结果|现在)(?:呢|怎么样了)?|那(?:个)?呢|还有呢|"
    r"(?:接着|继续)(?:说|说下去|查|做)?|说下去|怎么样了|再说说|有结果吗)[吧呀啊]?[，。！？,.!?…～~\s]*"
)
_ADJACENT = re.compile(r"取消|撤回|改为|别动|保留|不要|已完成|只完成|仅完成|尚未|未验收|更正|改口")
_RENUMBER = re.compile(r"^\s*(?:更正[，,：:\s]*)?(?:编号|单号|代号|号码|航次)(?:应为|改为|改成|写错)")
_REPLY = re.compile(r"^\s*(?:好(?:的)?[，,。！!\s]|同意|可以[，,。！!\s]|就按|就这么办|不行|先别|暂缓|不同意)")


# Only fold A-not-A at a plausible question boundary. In “摘要不要查” and
# “费用不用查” the first 要/用 belongs to a noun, so the veto must stand.
_RECALL_QUESTION = re.compile(
    r"(^|[^\w]|你|您|我|我们|咱们|你们|那|现在|这次|这轮|还|到底|究竟|请问|看看|试试|一下)"
    r"(能|要|用|可|查|搜|检索|调取|回忆|召回|看|读|读取|翻|参考|使用|调用)不\2"
)


def skip_recall(text):
    # Keep scanning the whole prompt for independent vetoes, including “能不能不查”.
    return bool(_SKIP.search(_RECALL_QUESTION.sub(r"\1\2", text)))


@dataclass(frozen=True)
class Ticket:
    project: str
    sid: str
    generation: int
    epoch: int
    mode: str
    roots: tuple[str, ...]
    turn: int = 0
    extra: bool = False
    deadline: float = float("inf")


def _floor(scores, specific):
    relative = .9 * max(scores.values(), default=0)
    return relative if specific else max(relative, .70)


class Engine:
    recorder = None

    def __init__(self, home, *, embedder=None, remote=None, budget=Budget(),
                 wait_seconds=20, sync_seconds=.25, search_seconds=60,
                 threshold=.60, auto_index=True, **store_options):
        self.s = Store(home, **store_options)
        self.budget = budget
        self.delivery = Delivery(self.s, budget)
        self.vectors = VectorIndex(self.s, embedder, threshold) if embedder else None
        self.graph = GraphIndex(self.s, remote) if remote else None
        self.workers = IndexWorkers(self.vectors, self.graph)
        self.auto_index = auto_index
        self.sync_seconds = sync_seconds
        self.wait_seconds = wait_seconds
        self.search_seconds = search_seconds
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="recall")
        self.signal = threading.Condition(self.s.lock)
        self.queries = {}
        self.runs = {}
        self.futures = set()
        self.closed = False
        self.s.on_invalidate = self._purge
        if auto_index:
            self.recover()

    def _purge(self, project):
        for sid, in self.s.db.execute("SELECT sid FROM sessions WHERE project=?", (project,)):
            self.queries.pop(sid, None)
            self.runs.pop(sid, None)
        self.signal.notify_all()

    def _submit(self, fn, *args):
        with self.signal:
            future = self.pool.submit(fn, *args)
            self.futures.add(future)
            def done(f):
                with self.signal:
                    self.futures.discard(f)
                    self.signal.notify_all()
            future.add_done_callback(done)
            return future

    def busy(self):
        with self.signal:
            return bool(self.futures) or not self.workers.wait(0)

    def close(self):
        with self.signal:
            self.closed = True
            self.signal.notify_all()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.workers.close()
        self.queries.clear()
        self.s.close()

    def recover(self):
        self.s.expire()
        with self.s.lock:
            graphs = self.graph and self.graph.prepare() is not None
            vectors = self.vectors and self.s.db.execute("""SELECT 1 FROM projects JOIN messages
                    USING(project) WHERE recall AND embedding LIMIT 1""").fetchone()
        self.workers.resume(graph=bool(graphs), vectors=bool(vectors))

    def append(self, project, sid, messages):
        ids = self.s.append_many(project, sid, messages)
        if self.recorder:
            with self.s.lock:
                ctx = self.queries.get(sid, {})
                if ctx.get("sample"):
                    ctx["sample"].confirm(sid, ctx, messages, ids)
        if self.auto_index:
            self.workers.resume()
        return ids

    def finish(self, project, sid, cause="end"):
        n = self.s.finish(project, sid, cause)
        if n and self.auto_index:
            self.workers.resume(vectors=False)
        return n

    def cancel(self, project, sid):
        with self.signal, self.s.write() as db:
            self.s.session(project, sid)
            db.execute("UPDATE sessions SET generation=generation+1,mode='off' WHERE sid=?", (sid,))
            db.execute("DELETE FROM active WHERE sid=?", (sid,))
            self.queries.pop(sid, None)
            self.runs.pop(sid, None)
            self.signal.notify_all()

    def _current(self, ticket):
        with self.s.lock:
            if (self.closed or time.monotonic() >= ticket.deadline
                    or (self.graph and (self.graph.blocked() or self.graph.offline(ticket.sid)))):
                return False
            row = self.s.session(ticket.project, ticket.sid)
            return (row["generation"] == ticket.generation and row["mode"] == ticket.mode
                    and (not ticket.extra or ticket.turn == row["turn"])
                    and self.s.policy(ticket.project)["epoch"] == ticket.epoch
                    and bool(self.s.sources(ticket.project, ticket.mode)))

    def _put(self, sid, turn, mid, via, score, fresh):
        self.s.db.execute("""INSERT INTO active(sid,mid,via,score,hit,fresh) VALUES(?,?,?,?,?,?)
            ON CONFLICT(sid,mid) DO UPDATE SET score=max(active.score,excluded.score),
                hit=excluded.hit,via=excluded.via,fresh=excluded.fresh""",
                          (sid, mid, via, score, turn, fresh))

    def _trim(self, sid):
        self.s.db.execute("""DELETE FROM active WHERE sid=? AND mid NOT IN
            (SELECT mid FROM active WHERE sid=? ORDER BY hit DESC,score DESC,mid LIMIT ?)""",
                           (sid, sid, self.budget.active))

    def publish(self, ticket, mapping):
        """Atomically accept or reject a whole batch of source-to-seed pointers."""
        s = self.s
        with self.signal:
            if not self._current(ticket):
                return False
            sid = ticket.sid
            turn = s.session(ticket.project, sid)["turn"]
            eligible = {}
            for mid, via in mapping.items():
                root = s.db.execute("SELECT hit FROM active WHERE sid=? AND mid=?", (sid, via)).fetchone()
                if via not in ticket.roots or not root or any(
                        not s.get(ticket.project, m, mode=ticket.mode) for m in (mid, via)):
                    return False
                eligible[mid] = (via, turn if ticket.extra else root["hit"])
            with s.write():
                for mid, (via, hit) in eligible.items():
                    old = s.db.execute("SELECT hit FROM active WHERE sid=? AND mid=?", (sid, mid)).fetchone()
                    if old and old[0] == turn:
                        continue
                    self._put(sid, hit, mid, via, .75, int(hit == turn))
                self._trim(sid)
            # A local hit may still have missed the first batch. Give just the
            # first such published pointer one chance at the next tool pull.
            ctx = self.queries.get(sid, {})
            dropped = ctx.get("first_dropped")
            if dropped and ticket.turn == turn == ctx.get("turn"):
                for mid, (_, hit) in eligible.items():
                    if hit == turn and mid in dropped:
                        ctx["tool_retry"] = mid
                        del ctx["first_dropped"]
                        break
            self.signal.notify_all()
            return True

    def _start(self, project, sid, seeds, *, supplement=False, extra=None, limit=None):
        """Called under the store lock. Only an actual search advances the ticket."""
        s = self.s
        context = self.queries.get(sid)
        if not seeds or not self.graph or not context or not context["remote"] or context.get("supplemented"):
            return None
        row = s.session(project, sid)
        if row["mode"] == "off" or row["attempts"] >= 2 or (supplement and row["attempts"]):
            return None
        eligible = []
        for mid in seeds:
            msg = s.get(project, mid, mode=row["mode"])
            if msg and approved(s, msg, "candidate"):
                eligible.append(mid)
        deadline = context.setdefault("background_limit", time.monotonic() + min(60, self.search_seconds))
        if limit is not None:
            deadline = min(deadline, limit)
        if not eligible or deadline <= time.monotonic():
            return None
        with s.write() as db:
            db.execute("UPDATE sessions SET generation=generation+1,attempts=attempts+1 WHERE sid=?", (sid,))
        ticket = Ticket(project, sid, row["generation"] + 1, s.policy(project)["epoch"],
                        row["mode"], tuple(eligible), row["turn"], limit is not None, deadline)
        if limit is not None:
            context["supplemented"] = True
        self.runs[sid] = (ticket, "running", deadline)
        self._submit(self._explore, ticket, extra or context["question"], eligible, deadline)
        return ticket

    def _explore(self, ticket, question, eligible, deadline):
        status = "unavailable"
        started = time.monotonic()
        sample = None
        try:
            with self.signal:
                context = self.queries.get(ticket.sid, {})
                if context.get("turn") == ticket.turn:
                    sample = context.get("sample")
            def offered(ids):
                with self.signal:
                    if not self._current(ticket):
                        return False
                    if context.get("turn") == ticket.turn:
                        context.setdefault("offered", set()).update(ids)
                    return True
            def step(**fields):
                sample.emit("hop", run=ticket.generation, **fields)
            def publish(mapping):
                accepted = self.publish(ticket, mapping)
                if sample:
                    sample.emit("publish", run=ticket.generation, links=mapping, accepted=accepted)
                return accepted
            status = self.graph.walk(ticket.project, ticket.mode, question, eligible,
                                     lambda: self._current(ticket),
                                     publish, deadline=deadline, offered_ids=offered,
                                     **({"report": step} if sample else {}))
        except (Offline, OSError, ValueError):
            status = "unavailable"
        finally:
            with self.signal:
                run = self.runs.get(ticket.sid)
                if run and run[0] == ticket:
                    if time.monotonic() >= deadline:
                        status = "timeout"
                    self.runs[ticket.sid] = (ticket, status, deadline)
                self.signal.notify_all()
                if sample:
                    sample.emit("walk", run=ticket.generation, roots=ticket.roots, extra=ticket.extra,
                                status=status, elapsed_ms=ms(started))

    def _activate(self, project, sid, turn, seeds, *, follow=False, late=False):
        s = self.s
        state = s.session(project, sid)
        if state["turn"] != turn or state["mode"] == "off" or self.closed:
            return
        mode = state["mode"]
        prior = {r["mid"]: r for r in s.db.execute("SELECT * FROM active WHERE sid=?", (sid,))}
        direct = {}
        blocked = {}
        codes = identifiers(self.queries.get(sid,{}).get("anchors",()))
        with s.write() as db:
            for rank, mid in enumerate(seeds):
                row = s.get(project, mid, mode=mode)
                if not row or conflicts(codes,row["body"]):
                    blocked[mid] = "unavailable" if not row else "conflict"
                    continue
                direct[mid] = row
                self._put(sid, turn, mid, mid, 2.0 - rank*.03, int(late and mid not in prior))
            # Revalidate a late path against this question's actual roots.
            for mid, old in prior.items():
                if mid in direct:
                    continue
                if old["via"] in direct or (follow and old["hit"] == turn-1):
                    db.execute("UPDATE active SET hit=? WHERE sid=? AND mid=?", (turn, sid, mid))
            for mid, row in direct.items():
                for other in self._adjacent(project, row, mode, codes):
                    if other["mid"] not in direct:
                        self._put(sid, turn, other["mid"], mid, .8, int(late and other["mid"] not in prior))
            self._trim(sid)
        if direct.keys() - prior.keys():
            self._start(project, sid, list(direct))
        ctx = self.queries.get(sid, {})
        if ctx.get("sample"):
            ctx["sample"].candidates(ctx, ctx.pop("scores", None), seeds, direct, blocked,
                                     lambda scores: _floor(scores, ctx["targeted"]), late)
        self.signal.notify_all()

    def _adjacent(self, project, row, mode, codes):
        """Do not let intervening assistant progress hide the next user correction."""
        before = self.s.neighbor(project, row["mid"], -1, mode=mode)
        if before:
            body = row["body"]
            same_turn = row["turn"] and row["turn"] == before["turn"]
            same_code = codes and codes.intersection(identifiers(terms(before["body"])))
            needs_context = _REPLY.match(body) or (
                (not codes or same_code or row["phase"] != "user")
                and (len(body) <= 8 or _ADJACENT.search(body)))
            if _RENUMBER.match(body) or ((same_turn or needs_context) and not conflicts(codes, before["body"])):
                yield before
        current = row
        following = False
        for _ in range(min(self.budget.active, 16)):
            nxt = self.s.neighbor(project, current["mid"], 1, mode=mode)
            if not nxt:
                break
            if conflicts(codes, nxt["body"]) and not _RENUMBER.match(nxt["body"]):
                break
            if nxt["phase"] == "user":
                if following or not (_ADJACENT.search(nxt["body"]) or _REPLY.match(nxt["body"])
                                     or len(nxt["body"]) <= 6):
                    break
                following = True
            if nxt["phase"] != "commentary" or nxt["turn"] == row["turn"]:
                yield nxt
            current = nxt

    def _semantic(self, project, sid, turn, text, mode):
        started = time.monotonic()
        ctx = None
        try:
            with self.s.lock:
                state = self.s.session(project, sid)
                if self.closed or state["turn"] != turn or state["mode"] != mode:
                    return {}
                ctx = self.queries.get(sid)
            return self.vectors.search(project, text, self.budget.candidates, mode=mode, exclude=sid)
        except (Unavailable, OSError, ValueError):
            return None  # A failed semantic lookup is different from zero hits.
        finally:
            if ctx and ctx.get("sample"):
                ctx["vector_ms"] = ms(started)

    def _late(self, future, project, sid, turn):
        with self.signal:
            if self.closed or sid not in self.queries:
                return
            context = self.queries[sid]
            if context["turn"] != turn:
                return
            context["pending"] = False
            semantic = None if future.cancelled() or future.exception() else future.result()
            context["semantic_failed"] = semantic is None
            if context.get("sample"):
                context["scores"] = semantic
            ranked = self._combine(context["literal"], semantic if semantic is not None else {}, context["targeted"])
            self._activate(project, sid, turn, ranked, late=True)
            self.signal.notify_all()

    def _combine(self, lexical, semantic, specific):
        def qualified(scores):
            if not scores:
                return []
            floor = _floor(scores, specific)
            return [mid for mid, score in scores.items() if score >= floor]

        fused = {}
        for result in (lexical, qualified(semantic)):
            for i, mid in enumerate(result):
                fused[mid] = fused.get(mid, 0) + 1 / (10 + i)
        limit = self.budget.candidates
        ranked = sorted(fused, key=fused.get, reverse=True)[:limit]
        if len(ranked) < limit and isinstance(semantic, Matches):
            ranked.extend(mid for mid in qualified(semantic.cues) if mid not in fused)
        return ranked[:limit]

    def prompt(self, project, sid, nonce, text, *, mode="all", allow_remote=False,
               strategy="mixed", offline=False, approved_epoch=None):
        """A prompt is not itself authorization to archive it."""
        started = time.monotonic()
        label(nonce)
        s = self.s
        if strategy not in ("mixed", "literal", "semantic") or mode not in ("all", "local", "turn", "off"):
            raise ValueError("invalid recall options")
        if mode in ("off","turn") or not safe_text(text) or skip_recall(text):
            mode = "off"
        elif _LOCAL.search(text):
            mode = "local"
        future = None
        with self.signal:
            with s.write() as db:
                old = s.session(project, sid, create=True)
                fresh = db.execute("INSERT OR IGNORE INTO prompt_receipts VALUES(?,?)",
                                   (sid, nonce)).rowcount
                if not fresh and old["nonce"] != nonce:
                    return empty("stale")
                if old["nonce"] == nonce:
                    # A replay cannot relax a restriction or keep a revoked run alive.
                    narrowed = (mode=="off" or (mode=="local" and old["mode"]=="all")
                                or offline or not exportable(text))
                    if not narrowed or old["mode"]=="off":
                        return empty("duplicate")
                    mode = "off"
                if not s.sources(project, mode):
                    mode = "off"
                turn = old["turn"] + 1
                policy = s.policy(project)
                restricted = (mode == "off" or offline or not exportable(text)
                              or (s.automatic and not allowed(text, "question")))
                remote = (mode != "off" and allow_remote is True and not restricted
                          and (not s.automatic or approved_epoch == policy["epoch"])
                          and (approved_epoch is None or approved_epoch == policy["epoch"])
                          and bool(policy["remote"]))
                # A local-only follow-up can still use a previously authorised result.
                invalidate = (mode != old["mode"] or mode == "off" or
                              (bool(restricted) and sid in self.runs))
                db.execute("""UPDATE sessions SET turn=?,nonce=?,mode=?,waited=0,spent=0,
                    attempts=0,generation=generation+? WHERE sid=?""", (turn, nonce, mode, int(invalidate), sid))
                if invalidate:
                    self.runs.pop(sid, None)
                    db.execute("DELETE FROM active WHERE sid=?", (sid,))
                else:
                    db.execute("UPDATE active SET score=score*.8,fresh=0 WHERE sid=?", (sid,))
                    db.execute("DELETE FROM active WHERE sid=? AND score<.08", (sid,))
            self.signal.notify_all()
            sample = (self.recorder.begin(sid, nonce, text, policy, turn, started)
                      if self.recorder and not restricted else None)
            if mode == "off" or _SHORT.fullmatch(text.strip()):
                self.queries.pop(sid, None)
                return empty("denied" if mode == "off" else "empty")
            words = terms(text)
            previous = self._previous(project, sid, turn, text, policy)
            question = excerpt(text) if s.automatic and remote else text
            ctx = self.queries[sid] = dict(turn=turn, remote=remote, question=question if remote else "",
                                           **previous,
                                           anchors=words[:40],targeted=targeted(text,words),
                                           literal={}, pending=False, semantic_failed=False, sample=sample)
            if strategy != "literal" and policy["embedding"]:
                if self.vectors:
                    future = self._submit(self._semantic, project, sid, turn, text, mode)
                else:
                    ctx["semantic_failed"] = True
            if strategy != "semantic":
                before = time.monotonic()
                ctx["literal"] = s.lexical(project, text, self.budget.candidates, mode=mode, exclude=sid)
                ctx["literal_ms"] = ms(before)
        semantic = {}
        delayed = None
        if future:
            try:
                semantic = future.result(timeout=max(0, started+self.sync_seconds-time.monotonic()))
            except TimeoutError:
                delayed = future
        with self.signal:
            if self.queries.get(sid) is not ctx:
                return empty("stale")
            ctx["pending"] = delayed is not None
            if semantic is None:
                ctx["semantic_failed"] = True
            if sample:
                ctx["scores"] = semantic
            ranked = self._combine(ctx["literal"], semantic if semantic is not None else {}, ctx["targeted"])
            follow = bool(len(text) <= 24 and _FOLLOW.fullmatch(text.strip()))
            self._activate(project, sid, turn, ranked, follow=follow)
            if delayed:
                delayed.add_done_callback(lambda f: self._late(f, project, sid, turn))
            return self._pull(project, sid, "user", turn)

    def _previous(self, project, sid, turn, text, policy):
        return {}

    def _pull(self, project, sid, entry, turn):
        ctx = self.queries.get(sid, {})
        current = visit.get()
        if current is not None and ctx.get("turn") == turn:
            current["sample"] = ctx.get("sample")
        run = self.runs.get(sid)
        status = "unavailable" if ctx.get("semantic_failed") else "not_started"
        if run:
            status = run[1]
        if ctx.get("pending"):
            status = "running"
        dropped = set() if entry == "user" and ctx.get("remote") else None
        retry = ctx.get("tool_retry") if entry == "tool" and ctx.get("turn") == turn else None
        result = self.delivery.pull(project, sid, entry, anchors=ctx.get("anchors", ()),
                                    turn=turn, status=status, dropped=dropped, retry=retry)
        if dropped:
            ctx["first_dropped"] = dropped
        if retry is not None:
            del ctx["tool_retry"]
        # A wait or compaction may already have delivered the original.
        if entry in ("wait", "compact"):
            shown = {item["id"] for item in result["items"]}
            if "first_dropped" in ctx:
                ctx["first_dropped"].difference_update(shown)
            if ctx.get("tool_retry") in shown:
                del ctx["tool_retry"]
        return result

    def tool(self, project, sid):
        with self.signal:
            turn = self.s.session(project, sid)["turn"]
            return self._pull(project, sid, "tool", turn)

    def wait(self, project, sid):
        deadline = time.monotonic() + self.wait_seconds
        with self.signal:
            state = self.s.session(project, sid)
            turn = state["turn"]
            if state["mode"] == "off" or state["waited"]:
                return empty("denied" if state["mode"] == "off" else "already_waited")
            with self.s.write() as db:
                db.execute("UPDATE sessions SET waited=1 WHERE sid=?", (sid,))
            tried = False
            while not self.closed:
                state = self.s.session(project, sid)
                if state["turn"] != turn or state["mode"] == "off":
                    return empty("stale")
                result = self._pull(project, sid, "wait", turn)
                if result["items"] or result["status"] == "budget":
                    return result
                run = self.runs.get(sid)
                ctx = self.queries.get(sid, {})
                pending = ctx.get("pending")
                if not pending and not state["attempts"]:
                    seeds = [r[0] for r in self.s.db.execute(
                        "SELECT mid FROM active WHERE sid=? AND hit=? ORDER BY score DESC", (sid, turn))]
                    if not seeds:
                        return empty("unavailable" if ctx.get("semantic_failed") else "empty")
                    if run and set(run[0].roots).isdisjoint(seeds):
                        run = None
                    if not tried and (not run or run[1] != "running"):
                        tried = True
                        if self._start(project, sid, seeds, supplement=True):
                            continue
                if not pending and (not run or run[1] != "running"):
                    return empty(run[1] if run else "unavailable")
                end = min(deadline, run[2]) if run and run[1] == "running" else deadline
                left = end-time.monotonic()
                if left <= 0:
                    return empty("timeout")
                self.signal.wait(left)
            return empty("cancelled")

    def compact(self, project, sid):
        with self.signal:
            self.finish(project, sid, "compact")
            state = self.s.session(project, sid)
            return self._pull(project, sid, "compact", state["turn"])
