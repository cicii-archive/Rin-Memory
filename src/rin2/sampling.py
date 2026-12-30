"""Local, best-effort retrieval observations. Never serialize a request or result."""
from contextvars import ContextVar
import json
import sqlite3
import time

from .signals import signals
from .store import capture_eligible, utc


# Each synchronous service request owns its delivery decisions. Worker threads
# receive only a bound Sample, never the mutable request or its prompt.
visit = ContextVar("recall_visit", default=None)


def ms(start):
    return round((time.monotonic() - start) * 1000, 2)


class Recorder:
    def __init__(self, store, home):
        self.store = store
        self.home = home
        self.errors = 0
        self.ready = False
        try:
            store.db.execute("""CREATE TABLE IF NOT EXISTS recall_samples(
                seq INTEGER PRIMARY KEY, stamp TEXT NOT NULL,
                origin TEXT NOT NULL REFERENCES messages(mid) ON DELETE CASCADE,
                kind TEXT NOT NULL, data TEXT NOT NULL)""")
            store.db.execute("""CREATE INDEX IF NOT EXISTS sample_origin ON recall_samples(origin)""")
            self.ready = True
        except sqlite3.Error:
            self.errors += 1

    def enabled(self):
        return self.ready and not ((self.home / "disabled").exists() or (self.home / "no-sampling").exists())

    def begin(self, sid, nonce, text, policy, turn, started):
        try:
            if (visit.get() is None or not policy["record"] or not self.enabled()
                    or not capture_eligible(text)):
                return None
            # The host usually submits a prompt before the completed item.
            row = self.store.db.execute("""SELECT mid FROM messages
                WHERE sid=? AND pos=(SELECT max(pos) FROM messages WHERE sid=?)
                AND phase='user' AND turn=? AND body=?""", (sid, sid, nonce, text)).fetchone()
            sample = Sample(self, row[0] if row else None, policy["epoch"], turn, started)
            visit.get()["sample"] = sample
            return sample
        except Exception:
            self.errors += 1
        return None

    def dispatch(self, engine, req, dispatch):
        from .delivery import render
        started = time.monotonic()
        state = {}
        token = visit.set(state)
        try:
            result = dispatch(req)
        finally:
            visit.reset(token)
        sample = state.get("sample")
        if sample and not (req["event"] == "tool" and not result.get("items") and not state.get("choices")):
            try:
                flags = {}
                if req["event"] == "user":
                    request, correction = signals(req["text"])
                    flags = dict(recall_request=request, possible_correction=correction)
                sample.emit("batch", entry=req["event"], status=result["status"],
                            batch=result.get("batch"), elapsed_ms=ms(started),
                            cap=engine.budget.bytes, turn_cap=engine.budget.turn_bytes,
                            size=len(render(result).encode()), more=bool(result.get("more")),
                            inform=bool(result.get("inform")), choices=state.get("choices", {}),
                            items=[[i["id"], *i["span"], i["excerpt"]] for i in result["items"]],
                            **flags)
            except Exception:
                self.errors += 1
        return result


class Sample:
    def __init__(self, recorder, origin, epoch, turn, started):
        self.recorder = recorder
        self.origin = origin
        self.epoch = epoch
        self.turn = turn
        self.started = started
        self.pending = []

    def confirm(self, sid, ctx, messages, ids):
        """After append commits, bind only the exact current prompt. Never backfill."""
        rec = self.recorder
        try:
            with rec.store.lock:
                if self.origin or not rec.enabled():
                    self.pending.clear()
                    return
                for msg, mid in zip(messages, ids):
                    if msg.phase != "user" or msg.body != ctx.get("text"):
                        continue
                    row = rec.store.db.execute("""SELECT 1 FROM sessions WHERE sid=?
                        AND turn=? AND nonce=? AND mode<>'off'""", (sid, self.turn, msg.turn)).fetchone()
                    if row:
                        self.origin = mid
                        with rec.store.write():
                            self._save(self.pending)
                        self.pending.clear()
                        break
        except Exception:
            rec.errors += 1

    def _save(self, events):
        # Recheck grants, including invalidation while a model ran.
        self.recorder.store.db.executemany("""INSERT INTO recall_samples(stamp,origin,kind,data)
            SELECT ?,m.mid,?,? FROM messages m JOIN projects p USING(project)
            WHERE m.mid=? AND p.record AND p.recall AND p.epoch=?""",
            ((stamp, kind, data, self.origin, self.epoch) for stamp, kind, data in events))

    def candidates(self, ctx, semantic, ranked, direct, blocked, floor, late):
        try:
            raw = semantic if semantic is not None else {}
            cues = getattr(raw, "cues", {})
            raw_floor, cue_floor = floor(raw), floor(cues)
            base = set(ctx["literal"]) | {mid for mid, score in raw.items() if score >= raw_floor}
            def lane(scores, threshold=0):
                return [[mid, round(score, 6), "below_floor" if score < threshold else
                         "capacity" if mid not in ranked else blocked.get(mid, "accepted")]
                        for mid, score in scores.items()]
            self.emit("rank", late=late, pending=ctx["pending"], failed=ctx["semantic_failed"],
                      literal_ms=ctx.get("literal_ms"), vector_ms=ctx.get("vector_ms"),
                      timings=getattr(raw, "timings", None), raw_floor=raw_floor, cue_floor=cue_floor,
                      targeted=ctx["targeted"], lexical=lane(ctx["literal"]),
                      raw=lane(raw, raw_floor), cues=lane(cues, cue_floor),
                      cue_added=[mid for mid in ranked if mid not in base and mid in cues],
                      ranked=ranked, activated=list(direct))
        except Exception:
            self.recorder.errors += 1

    def emit(self, kind, **fields):
        rec = self.recorder
        try:
            data = json.dumps(dict(v=1, turn=self.turn, since_ms=ms(self.started), **fields),
                              separators=(",", ":"), allow_nan=False)
            with rec.store.lock:
                if not rec.enabled() or rec.store.db.in_transaction:
                    return
                event = (utc(), kind, data)
                if self.origin:
                    self._save([event])
                elif len(self.pending) < 128:
                    self.pending.append(event)
                else:
                    rec.errors += 1
        except Exception:
            rec.errors += 1
