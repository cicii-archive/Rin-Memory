"""Recovery reads only committed, still authorised work, with independent lanes."""
from contextlib import closing
import tempfile
import threading
import unittest

from rin2.engine import Engine
from rin2.store import Message
from rin2.deepseek import Offline
from rin2.ollama import Unavailable


class Lane:
    def __init__(self):
        self.vectors=[]
        self.graph=[]
        self.fail=False
        self.held=None
        self.started=threading.Event()
        self.next=threading.Event()
        self.background_done=threading.Event()

    def identity(self,timeout=2):
        return "synthetic-v1"

    def block(self,kind):
        if self.held==kind:
            self.started.set()
            if not self.next.wait(4):
                raise TimeoutError("test barrier")

    def embed(self,texts,timeout=30):
        if self.fail:
            raise Unavailable("offline")
        if texts!=["改写检索"]:
            self.vectors.extend(texts)
            self.block("vectors")
            if self.held=="graph":
                self.background_done.set()
        return [[1.,0.] for _ in texts]

    def build(self,records):
        if self.fail:
            raise Offline("offline")
        self.graph.extend(r["text"] for r in records if not r["context"])
        self.block("graph")
        if self.held=="vectors":
            self.background_done.set()
        return {"events":[dict(source_ids=[records[-1]["id"]],tag="合成更正",cues=["候选"])]}


class RecoveryCases(unittest.TestCase):
    def test_restart_only_still_approved_sources(self):
        with tempfile.TemporaryDirectory() as home:
            lane=Lane()
            lane.fail=True
            with closing(Engine(home,remote=lane,embedder=lane)) as e:
                for p,text in (("A","A41 已取消。"),("B","B42 已撤回。")):
                    e.s.configure(p,record=True,recall=True,embedding=True,remote=True)
                    e.append(p,"s"+p,[Message(1,"t","user",text,external=True)])
                    e.finish(p,"s"+p)
                self.assertTrue(e.workers.wait(4))
                self.assertEqual(set(e.workers.errors),{"graph","vectors"})
                self.assertEqual(e.prompt("A","r","n","A41",strategy="literal")["items"][0]["text"],"A41 已取消。")
                e.s.configure("B",record=False,recall=False,embedding=False,remote=False)
            lane.fail=False
            with closing(Engine(home,remote=lane,embedder=lane)) as e:
                self.assertTrue(e.workers.wait(4))
                self.assertEqual(lane.vectors,["A41 已取消。"])
                self.assertEqual(lane.graph,["A41 已取消。"])
                self.assertFalse(e.workers.errors)
                self.assertFalse(e.prompt("B","r2","n","B42")["items"])
                self.assertEqual(e.s.db.execute("SELECT count(*) FROM vectors").fetchone()[0],1)
                self.assertEqual(e.s.db.execute("SELECT count(*) FROM events").fetchone()[0],1)

    def test_independent_workers_with_either_lane_held(self):
        for held in ("graph","vectors"):
            with self.subTest(held=held),tempfile.TemporaryDirectory() as home:
                lane=Lane()
                lane.held=held
                with closing(Engine(home,remote=lane,embedder=lane)) as e:
                    e.s.configure("A",record=True,recall=True,embedding=True,remote=True)
                    mid=e.append("A","s",[Message(1,"t","user","TRIP10 已取消。",external=True)])[0]
                    e.finish("A","s")
                    try:
                        self.assertTrue(lane.started.wait(2))
                        self.assertTrue(lane.background_done.wait(2))
                        with e.workers.lock:
                            self.assertTrue(e.workers.lock.wait_for(lambda:e.workers.running=={held},2))
                        self.assertTrue(e.busy())
                        self.assertIn(mid,e.s.lexical("A","TRIP10"))
                        self.assertEqual(bool(e.vectors.search("A","改写检索")),held=="graph")
                        self.assertEqual(bool(e.s.db.execute("SELECT 1 FROM events").fetchone()),held=="vectors")
                    finally:
                        lane.next.set()
                    self.assertTrue(e.workers.wait(4))
                    self.assertFalse(e.workers.errors)

    def test_over_budget_message_does_not_block_other_graph_work(self):
        lane = Lane()
        long = "LARGE52 " + "乙" * 8400
        texts = ["HEAD51 尚未决定。", long, "NEXT53 已取消。"]
        with tempfile.TemporaryDirectory() as home:
            with closing(Engine(home, remote=lane, auto_index=False)) as e:
                e.s.configure("A", record=True, recall=True, remote=True)
                ids = e.append("A", "s", [Message(i,str(i),"user",text,external=True)
                                          for i,text in enumerate(texts,1)])
                e.finish("A", "s")
                e.append("A", "other", [Message(1,"t","user","OTHER54 已核对。",external=True)])
                e.finish("A", "other")
            with closing(Engine(home, remote=lane)) as e:
                self.assertTrue(e.workers.wait(3))
                self.assertEqual(lane.graph, [texts[0], texts[2], "OTHER54 已核对。"])
                from rin2.service import Service
                from types import SimpleNamespace
                service = SimpleNamespace(home=home, config={"roots":{"A":""}}, engine=e, s=e.s)
                info = Service.dispatch(service, {"project":"A", "event":"inspect"})
                self.assertEqual((info["ready"], info["graph_over_limit"]), (3,1))
                self.assertEqual([tuple(r) for r in e.s.db.execute(
                    "SELECT first_pos,ready FROM segments WHERE sid='s' ORDER BY seg")],
                    [(1,1), (2,0), (3,1)])
                self.assertIsNone(e.graph.prepare())
                self.assertEqual(e.s.get("A",ids[1])["body"], long)
                self.assertIn(ids[1], e.s.lexical("A", "LARGE52"))
                self.assertFalse(e.workers.errors)
