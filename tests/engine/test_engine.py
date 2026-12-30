from concurrent.futures import ThreadPoolExecutor
import tempfile
import threading
import time
import unittest

from rin2.engine import Engine
from rin2.store import Message, Denied
from rin2.delivery import render
from rin2.ollama import Unavailable


class Gate:
    """Expose one late result through a graph edge. No lookup uses test labels."""
    def __init__(self):
        self.block = threading.Event()
        self.started = threading.Event()
        self.calls = 0
        self.invalid = False

    def build(self, records, timeout=30):
        return {"events": [{"source_ids": [records[-1]["id"]], "tag": "合成运输记录",
                            "cues": ["路线" + records[-1]["text"][0]]}]}

    def step(self, question, records, timeout):
        self.calls += 1
        self.started.set()
        self.block.wait(min(5, timeout))
        if self.invalid:
            return {"select": ["bogus"], "expand": []}
        return {"select": [r["id"] for r in records if "回执" in r["text"]], "expand": []}


def contents(result):
    return [item["text"] for item in result["items"]]


class EngineCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.gate = Gate()
        self.e = Engine(self.temp.name, remote=self.gate, auto_index=False, wait_seconds=1)
        self.addCleanup(lambda: self.e.close())
        self.addCleanup(self.gate.block.set)
        self.e.s.configure("A", record=True, recall=True, remote=True)
        self.e.s.configure("B", record=True, recall=True, remote=True)

    def pair(self, project="A", mark="MINT71", route="甲"):
        ids = []
        for i, line in enumerate([route+mark+" 计划发货", route+"回执只确认收到草稿"]):
            sid = mark+str(i)
            ids.extend(self.e.append(project, sid, [Message(1, "t", "user", line, external=True)]))
            self.e.finish(project, sid)
            self.assertTrue(self.e.graph.build())
        return ids

    def query(self, project="A", sid="r", nonce="n1", mark="MINT71"):
        return self.e.prompt(project, sid, nonce, mark+" 怎样了？", allow_remote=True)

    def settle(self):
        with self.e.signal:
            self.assertTrue(self.e.signal.wait_for(lambda: not self.e.futures, 3))

    def test_correction_across_progress_and_fresh_sessions(self):
        e = self.e
        lines = ["OAK82 交付码 XW751。请同时准备文档和表格。", "准备。", "第一份还在整理。",
                 "取消表格，原件不要动。", "只完成草稿。"]
        phases = ["user", "commentary", "final", "user", "final"]
        mids = e.append("A", "src", [Message(i+1, str(int(i>2)), phase, body)
                                      for i,(phase,body) in enumerate(zip(phases, lines))])
        e.finish("A","src")
        e.close()
        e = self.e = Engine(self.temp.name, auto_index=False)
        r = e.prompt("A", "qa", "n", "OAK82 的交付码和最新要求？")
        self.assertEqual([x["id"] for x in r["items"]], mids)
        self.assertEqual(contents(r), lines)
        self.assertFalse(e.prompt("A","qa","n","OAK82")["items"])
        self.assertFalse(e.prompt("B","qb","n","OAK82")["items"])
        with self.assertRaises(Denied):
            e.wait("B", "qa")
        self.assertFalse(e.prompt("A","off","n","OAK82",mode="off")["items"])
        self.assertEqual(e.s.db.execute("SELECT count(*) FROM messages").fetchone()[0], 5)

    def test_inflight_active_wait_returns_new_only(self):
        self.pair()
        e = self.e
        self.assertEqual(contents(self.query()), ["甲MINT71 计划发货"])
        self.assertTrue(self.gate.started.wait(1))
        with ThreadPoolExecutor() as pool:
            waiting = pool.submit(e.wait, "A", "r")
            self.gate.block.set()
            self.assertEqual(contents(waiting.result(2)), ["甲回执只确认收到草稿"])
        self.assertEqual(e.wait("A", "r")["status"], "already_waited")
        self.assertFalse(e.tool("A", "r")["items"])
        self.assertEqual(self.gate.calls, 1)

    def test_no_change_no_semantic_or_pull(self):
        self.pair()
        e = self.e
        self.query()
        self.assertTrue(self.gate.started.wait(1))
        n = e.delivery.pulls
        for _ in range(10):
            self.assertEqual(render(e.tool("A","r")), "")
        self.assertEqual(e.delivery.pulls, n)
        self.gate.block.set()
        self.settle()
        self.assertEqual(contents(e.tool("A", "r")), ["甲回执只确认收到草稿"])
        self.assertFalse(e.tool("A", "r")["items"])
        self.assertEqual(e.delivery.pulls, n+1)
        self.assertEqual([x["entry"] for x in e.delivery.history("A","r")], ["user","tool"])

    def test_wait_timeout_and_offline_gap(self):
        self.pair()
        self.e.wait_seconds = .02
        self.query()
        self.assertEqual(self.e.wait("A","r")["status"], "timeout")
        self.gate.block.set()
        self.settle()
        self.assertEqual(self.gate.calls, 1)
        self.e.prompt("A","r","x2","离线查 MINT71",allow_remote=True)
        self.assertEqual(self.e.wait("A","r")["status"],"unavailable")
        self.assertEqual(self.gate.calls, 1)

    def test_cancel_and_reject_invalid_ids(self):
        self.pair()
        self.query()
        self.assertTrue(self.gate.started.wait(1))
        self.e.cancel("A","r")
        self.gate.block.set()
        self.settle()
        self.assertFalse(self.e.tool("A","r")["items"])
        self.gate.invalid = True
        self.query(sid="other")
        self.settle()
        self.assertEqual(self.e.wait("A","other")["status"], "unavailable")
        self.assertFalse(self.e.tool("A","other")["items"])

    def test_new_question_without_export_does_not_drop_local_result(self):
        self.pair()
        self.query()
        self.assertTrue(self.gate.started.wait(1))
        self.gate.block.set()
        self.settle()
        now = self.e.prompt("A","r","n2","那后来呢？")
        self.assertEqual(contents(now),["甲回执只确认收到草稿"])
        self.assertEqual(self.gate.calls,1)

    def test_no_remote_after_epoch_change(self):
        self.pair()
        epoch = self.e.s.policy("A")["epoch"]
        self.e.s.configure("A",recall=True)
        self.e.s.configure("A",record=True,recall=True,remote=True)
        answer = self.e.prompt("A","r","n1","MINT71",allow_remote=True,approved_epoch=epoch)
        self.assertEqual(contents(answer),["甲MINT71 计划发货"])
        self.assertEqual(self.e.wait("A","r")["status"],"unavailable")
        self.assertFalse(self.gate.calls)

    def test_revoke_share_before_late_result_and_regrant(self):
        self.pair()
        e = self.e
        e.s.share("A","B",True)
        self.assertTrue(self.query("B")["items"])
        self.assertTrue(self.gate.started.wait(1))
        e.s.share("A","B",False)
        self.assertFalse(e.delivery.history("B","r"))
        self.assertFalse(e.tool("B","r")["items"])
        self.assertFalse(self.query("B","new")["items"])
        e.s.share("A","B",True)
        self.gate.block.set()
        self.settle()
        self.assertFalse(e.wait("B","r")["items"])
        self.assertFalse(e.s.db.execute("SELECT * FROM active WHERE sid='r'").fetchall())

    def test_follow_up_uses_late_but_unrelated_is_silent(self):
        self.pair()
        self.query(sid="chat1")
        self.query(sid="chat2")
        self.assertTrue(self.gate.started.wait(1))
        self.gate.block.set()
        self.settle()
        self.assertEqual(len(self.e.delivery.history("A","chat1")), 1)
        self.assertEqual(contents(self.e.prompt("A","chat1","n2","那后来呢？",allow_remote=True)),
                         ["甲回执只确认收到草稿"])
        self.assertFalse(self.e.prompt("A","chat2","n2","写一首春雨的诗",allow_remote=True)["items"])
        self.assertFalse(self.e.tool("A","chat2")["items"])
        self.assertEqual(self.gate.calls, 2)

    def test_repeated_seeds_and_out_of_order(self):
        self.pair()
        self.pair(mark="MINT72",route="乙")
        self.query()
        first = self.e.runs["r"][0]
        self.assertTrue(self.gate.started.wait(1))
        self.query(nonce="n2")
        self.assertEqual(self.gate.calls,1)
        self.assertEqual(self.e.runs["r"][0], first)
        self.query(nonce="n3",mark="MINT72")
        self.assertNotEqual(self.e.runs["r"][0], first)
        self.gate.block.set()
        self.settle()
        self.assertEqual(contents(self.e.tool("A","r")), ["乙回执只确认收到草稿"])
        self.assertEqual(self.gate.calls, 2)

    def test_no_trigger_for_greeting_and_denial(self):
        self.pair()
        for i, q in enumerate(["你好","本轮别查 MINT71","只按本轮 MINT71","不要查 MINT71"]):
            self.assertFalse(self.e.prompt("A","r",str(i),q,allow_remote=True)["items"])
        self.assertEqual(self.gate.calls,0)

    def test_short_answer_timeout_of_vector_does_not_erase_literal(self):
        class Blocking:
            def search(_, *a, **kw):
                self.gate.block.wait(2)
                raise Unavailable()
        self.pair()
        self.e.vectors = Blocking()
        self.e.sync_seconds = .01
        self.e.s.configure("A", record=True, recall=True, embedding=True)
        start = time.perf_counter()
        r = self.query()
        self.assertLess(time.perf_counter()-start, 1.5)
        self.assertEqual(contents(r), ["甲MINT71 计划发货"])
        self.gate.block.set()
        self.settle()
        self.assertFalse(self.e.tool("A","r")["items"])

    def test_unrelated_topic_with_follow_prefix_must_stay_silent(self):
        self.pair()
        self.query()
        self.assertTrue(self.gate.started.wait(1))
        self.gate.block.set()
        self.settle()
        answer = self.e.prompt("A","r","n2","继续写一首春雨的诗。")
        self.assertFalse(answer["items"])
        self.assertFalse(self.e.tool("A","r")["items"])

    def test_explicit_denial_wins_over_local_scope_and_late_work(self):
        e=self.e
        self.pair()
        phrases=[("off","只查本项目"),("turn","只查本项目"),("all","只看本轮"),
                 ("all","别搜"),("all","请勿查询"),("all","不要回忆"),
                 ("all","仅根据这轮"),("all","拒绝调用记忆，请勿召回")]
        self.query(sid="pending")
        self.assertTrue(self.gate.started.wait(1))
        self.assertFalse(e.prompt("A","pending","n1","只查本项目 MINT71",mode="off")["items"])
        self.gate.block.set()
        self.settle()
        for i,(mode,prefix) in enumerate(phrases):
            sid=f"denied{i}"
            r=e.prompt("A",sid,"x",prefix+" MINT71",mode=mode,allow_remote=True)
            self.assertFalse(r["items"])
            self.assertEqual(r["status"],"denied")
            self.assertFalse(e.delivery.history("A",sid))
        for sid in ["pending"]+[f"denied{i}" for i in range(len(phrases))]:
            self.assertFalse(e.s.db.execute("SELECT 1 FROM active WHERE sid=?",(sid,)).fetchone())
            self.assertNotIn(sid,e.queries)
            self.assertFalse(e.tool("A",sid)["items"])
            self.assertFalse(e.wait("A",sid)["items"])
            self.assertFalse(e.compact("A",sid)["items"])
        self.assertEqual(self.gate.calls,1)
        self.assertTrue(e.prompt("A","allowed","x","只查本项目 MINT71")["items"])

    def test_unavailable_vector_is_not_a_clean_miss(self):
        e = self.e
        e.s.configure("A", record=True, recall=True, embedding=True)
        e.append("A", "author", [Message(1, "old", "user", "已经还书。")])

        class Broken:
            def search(_, *args, **kwargs):
                if kwargs["exclude"] == "late":
                    self.gate.block.wait(3)
                raise Unavailable()

        e.vectors = Broken()
        e.sync_seconds = .05
        for sid in ("fast", "late"):
            result = e.prompt("A", sid, "n1", "何时到馆", strategy="semantic")
            self.assertFalse(result["items"])
            if sid == "late":
                self.assertEqual(result["status"], "running")
                self.gate.block.set()
            self.assertEqual(e.wait("A", sid)["status"], "unavailable")
            self.assertFalse(e.tool("A", sid)["items"])
        e.prompt("A", "clean", "n1", "何时到馆", strategy="literal")
        self.assertEqual(e.wait("A", "clean")["status"], "empty")

    def test_empty_unrelated_turn_does_not_wait_for_the_old_ticket(self):
        self.pair()
        self.query()
        self.assertTrue(self.gate.started.wait(1))
        self.e.wait_seconds = .15
        result = self.e.prompt("A", "r", "n2", "写一首春雨的诗。")
        self.assertFalse(result["items"])
        self.assertEqual(self.e.wait("A", "r")["status"], "empty")
        self.gate.block.set()
        self.settle()
        self.assertFalse(self.e.tool("A", "r")["items"])
