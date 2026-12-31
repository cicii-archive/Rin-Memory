"""Offline end-to-end observations on disposable automatic services."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

from rin2.deepseek import DeepSeek, Offline
from rin2.delivery import render
from rin2.service import Service, initialize, profile
from rin2.store import Message
from rin2.signals import signals
from tests.integration.test_chat_scope import STAMP, FLAGS
from tests.engine.test_indexes import FakeVectors


class Sampling(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        root = path / "A"
        root.mkdir()
        self.home = initialize(path / "data", {"A": (root, dict(FLAGS, embedding=True))})
        self.model = FakeVectors()
        self.model.embed = Mock(wraps=self.model.embed)
        self.remote = DeepSeek()
        def fake(method, path, data, timeout):
            building = data["thinking"]["type"] == "enabled"
            answer = (dict(events=[dict(source_ids=["m0"], cues=["纸船"], tag="河岸")])
                      if building else dict(select=["m0"], expand=[]))
            return dict(usage=dict(prompt_tokens=39, completion_tokens=7),
                        choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answer)))])
        self.remote._request = Mock(side_effect=fake)
        with patch("rin2.ollama.Ollama", return_value=self.model), \
             patch("rin2.deepseek.DeepSeek", return_value=self.remote):
            self.service = Service(self.home, dict(profile(self.home), automatic=True, port=9, official=True))
        self.e = self.service.engine
        self.addCleanup(self.e.close)
        self.e.auto_index = False
        self.e.sync_seconds = 2
        self.s = self.e.s
        self.epoch = self.s.policy("A")["epoch"]
        self.question = "还记得上次河面上漂着什么吗？"
        self.mid, = self.e.append("A", "source", [Message(1,"t","user","书店里还有风筝。", STAMP, True)])
        self.e.finish("A","source")

    def events(self, kind):
        with self.s.lock:
            return [json.loads(r[0]) for r in self.s.db.execute(
                "SELECT data FROM recall_samples WHERE kind=? ORDER BY seq", (kind,))]

    def dispatch(self, entry, sid="reader", **args):
        return self.service.dispatch(dict(project="A", sid=sid, event=entry, **args))

    def ask(self, sid="reader", capture=True, remote=False, pos=1):
        nonce = "n" + str(pos)
        if capture:
            self.origin, = self.e.append("A", sid, [Message(pos, nonce, "user", self.question)])
        return self.dispatch("user", sid, nonce=nonce, text=self.question,
                             approved_epoch=self.epoch, allow_remote=remote)

    def index(self):
        self.assertTrue(self.e.graph.build())
        while self.e.vectors.fill():
            pass

    def test_graph_validation_reasons_and_worker_retry(self):
        cases = [
            (dict(cues=["A", "Ａ"]), "duplicate or empty normalized cue"),
            (dict(cues=["x" * 49]), "invalid cue length"),
            (dict(source_ids=["m99"]), "unknown source id"),
            (dict(tag="https://example.invalid/not-for-storage"), "unsafe index field"),
        ]
        for changes, reason in cases:
            event = dict(source_ids=["m0"], cues=["paper"], tag="boat")
            event.update(changes)
            with self.subTest(reason=reason), patch.object(self.remote, "build", return_value={"events":[event]}):
                self.e.workers.resume(vectors=False)
                self.assertTrue(self.e.workers.wait(3))
                self.assertEqual(self.e.workers.errors.get("graph"), "ValueError")
                failure = self.events("graph")[-1]
                self.assertFalse(failure["committed"])
                self.assertEqual(failure["failure_reason"], reason)
                self.assertNotIn("not-for-storage", json.dumps(failure))
                self.assertIsNotNone(self.e.graph.prepare())
        self.e.workers.resume(vectors=False)
        self.assertTrue(self.e.workers.wait(3))
        self.assertNotIn("graph", self.e.workers.errors)
        events = self.events("graph")
        self.assertEqual([r["failure_reason"] for r in events], [r for _, r in cases]+[None])
        self.assertTrue(events[-1]["committed"])
        self.assertEqual(events[-1]["tokens"], [39,7])

    def test_graph_no_free_text_on_error(self):
        for error, reason in [(ValueError("invalid cue length: sensitive-text"), "other value error"),
                              (Offline("sensitive-text"), "remote error"),
                              (Offline("incomplete output"), "incomplete output")]:
            with patch.object(self.remote, "build", side_effect=error):
                with self.assertRaises(type(error)) as caught:
                    self.e.graph.build()
            self.assertIs(caught.exception, error)
            self.assertEqual(self.events("graph")[-1]["failure_reason"], reason)
        self.assertNotIn("sensitive-text", json.dumps(self.events("graph")))
        self.assertEqual(self.e.recorder.errors, 0)

    def test_graph_preflight_does_not_reuse_token_counts(self):
        self.remote.last_call.tokens = (51, 17)
        with patch.object(self.e.graph, "max_chars", 1):
            with self.assertRaisesRegex(ValueError, "section exceeds remote budget"):
                self.e.graph.build()
        self.remote._request.assert_not_called()
        event, = self.events("graph")
        self.assertEqual(event["failure_reason"], "section exceeds remote budget")
        self.assertFalse(event["attempted"])
        self.assertIsNone(event["tokens"])

    def test_parity_costs_and_cascade(self):
        self.index()
        before = self.model.embed.call_count
        out = self.ask(remote=True)
        self.assertEqual([x["id"] for x in out["items"]], [self.mid])
        deadline = time.monotonic()+3
        while self.e.busy() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.model.embed.call_count, before+1)
        self.assertEqual(self.remote._request.call_count, 2)
        self.assertEqual(self.events("graph")[0]["tokens"], [39,7])
        rank, = self.events("rank")
        self.assertEqual(rank["raw"], [])
        self.assertEqual(rank["cues"], [[self.mid,1.0,"accepted"]])
        self.assertEqual(rank["activated"], [self.mid])
        self.assertEqual(rank["cue_added"], [self.mid])
        self.assertEqual(set(rank["timings"]), {"embed_ms", "raw_ms", "cue_ms"})
        batch, = self.events("batch")
        self.assertTrue(batch["recall_request"])
        self.assertEqual(batch["size"], len(render(out).encode()))
        self.assertEqual(batch["batch"], out["batch"])
        self.assertEqual(self.events("hop")[0]["tokens"], [39,7])
        self.assertEqual(self.events("walk")[0]["roots"], [self.mid])
        raw = str([tuple(r) for r in self.s.db.execute("SELECT * FROM recall_samples")])
        for text in (self.question, "纸船", "河岸", "书店", "reader"):
            self.assertNotIn(text, raw)
        self.assertEqual(self.dispatch("inspect")["sampling_errors"], 0)
        other = Sampling()
        self.addCleanup(other.doCleanups)
        other.setUp()
        (other.home/"no-sampling").touch()
        other.index()
        control = other.ask(remote=True)
        self.assertEqual(render(out), render(control))
        self.assertFalse(other.events("batch"))
        self.assertFalse(other.events("rank"))
        self.assertEqual(other.model.embed.call_count, self.model.embed.call_count)
        self.assertTrue(other.e.workers.wait(2))
        deadline = time.monotonic()+3
        while other.e.busy() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(other.remote._request.call_count, self.remote._request.call_count)
        self.assertFalse(other.events("hop"))
        self.s.delete("A", self.mid)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM recall_samples").fetchone()[0], 0)

    def test_requires_captured_prompt_and_current_grant(self):
        self.ask(capture=False)
        self.e.append("A", "wrong", [Message(1, "n1", "user", "另一条消息")])
        self.ask("wrong", capture=False)
        self.assertFalse(self.events("batch"))
        self.question = "你又忘了，应该是蓝色的"
        self.ask("other")
        self.assertTrue(self.events("batch")[0]["possible_correction"])
        old = self.e.queries["other"]["sample"]
        self.s.configure("A", recall=True)
        old.emit("walk", status="done")
        self.assertFalse(self.events("walk"))
        self.s.delete("A",self.origin)
        self.assertFalse(self.events("batch"))

    def test_late_vectors_and_no_extra_tool_samples(self):
        self.index()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.model.before = lambda: gate.wait(3)
        self.e.sync_seconds = .01
        first = self.ask()
        self.assertTrue(first["inform"])
        self.dispatch("tool")
        gate.set()
        waited = self.dispatch("wait")
        self.assertEqual(waited["items"][0]["id"], self.mid)
        self.assertEqual([r["late"] for r in self.events("rank")], [False,True])
        self.assertEqual([b["size"] for b in self.events("batch")],
                         [len(render(x).encode()) for x in (first,waited)])
        self.assertEqual(render(first).count("wait_for_memory()"), 1)

    def test_confirm_only_after_matching_archive(self):
        self.index()
        self.ask(capture=False)
        self.assertFalse(self.events("rank"))
        self.e.append("A", "reader", [Message(1, "wrong", "user", self.question)])
        self.assertFalse(self.events("rank"))
        self.e.append("A", "reader", [Message(2, "n1", "user", "不一样的提问")])
        self.assertFalse(self.events("batch"))
        self.ask("confirmed", capture=False)
        msg = Message(1, "n1", "user", self.question, STAMP)
        self.e.append("A", "confirmed", [msg])
        self.e.append("A", "confirmed", [msg])
        self.assertEqual(len(self.events("rank")), 1)
        self.assertEqual(len(self.events("batch")), 1)
        self.ask("paused", capture=False)
        (self.home/"no-sampling").touch()
        self.e.append("A", "paused", [msg])
        self.assertEqual(len(self.events("batch")), 1)

    def test_unwritable_observations_do_not_break_recall(self):
        self.index()
        self.s.db.execute("""CREATE TRIGGER sample_fault BEFORE INSERT ON recall_samples
                             BEGIN SELECT raise(ABORT,'test fault'); END""")
        self.assertEqual(self.ask()["items"][0]["id"], self.mid)
        self.assertGreater(self.e.recorder.errors,0)
        self.assertFalse(self.events("batch"))

    def test_batch_limits_seen_and_duplicate(self):
        for i in range(8):
            self.e.append("A", "s"+str(i), [Message(1,"t","user","水彩纸船"+str(i))])
        self.question = "水彩纸船"
        out = self.ask()
        self.assertEqual(len(out["items"]), 5)
        self.assertIn("items", self.events("batch")[0]["choices"].values())
        self.dispatch("user", nonce="n1", text=self.question)
        self.assertEqual(len(self.events("batch")),1)
        self.dispatch("wait")
        self.assertIn("seen", self.events("batch")[-1]["choices"].values())

    def test_delayed_writes_after_deletion(self):
        self.index()
        self.ask()
        old = self.e.queries["reader"]["sample"]
        self.s.delete("A", self.mid)
        old.emit("walk", roots=[self.mid])
        self.assertFalse(self.events("walk"))

    def test_review_flags(self):
        for text, expected in [("我记错了", (False, False)), ("请回忆一下，你记反了", (True, True)),
                               ("不用回忆了", (False,False)), ("你还记得上次聊天吗", (True, False))]:
            self.assertEqual(signals(text), expected)

    def test_indirect_corrections(self):
        for text in (
            "我怎么不记得自己说过要导出 CSV？", "我不记得我这样说过。",
            "我们上次不是这么决定的。", "我们之前好像不是这样约定的呀",
            "我印象中，好像不是这样。", "我记得不是这么回事啊",
            "不对，我说的是文件格式。", "不对呀，我指的是另一个项目",
            "请你再看看原文吧。", "要不你再核对一下原话？",
        ):
            with self.subTest(text=text):
                self.assertEqual(signals(text), (False, True))

    def test_ordinary_questions_are_not_corrections(self):
        for text in (
            "我怎么不记得文件放哪了", "我不记得他说过什么", "你确定吗？",
            "我们当初是怎么决定的？", "我印象里好像是这样。",
            "我说的是另一件事。", "对不对，我说的是这个吗？",
            "你再看看原文里的第二段，帮我翻译一下。", "不用再核对原话了。",
            "你还记得我说过什么吗？", "我不记得自己说过什么了。",
        ):
            with self.subTest(text=text):
                self.assertFalse(signals(text)[1])

    def test_indirect_correction_in_user_batch(self):
        self.question = "我怎么不记得自己说过要导出 CSV？"
        self.ask()
        batch, = self.events("batch")
        self.assertTrue(batch["possible_correction"])
        self.assertFalse(batch["recall_request"])
        self.assertNotIn(self.question, json.dumps(batch, ensure_ascii=False))
