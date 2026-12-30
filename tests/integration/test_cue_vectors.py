"""Synthetic tests of automatic cue retrieval, without network or host startup."""
import tempfile
import threading
import unittest
from unittest.mock import Mock

from rin2.delivery import render
from rin2.follow import LPlus
from rin2.store import Message
from rin2.vectors import Matches
from tests.integration.test_chat_scope import FLAGS, STAMP, Sink
from tests.engine.test_indexes import FakeVectors


class CueVectors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = FakeVectors()
        self.e = LPlus(tmp.name, automatic=True, remote=Sink(), embedder=self.client,
                       auto_index=False, wait_seconds=2)
        self.addCleanup(self.e.close)
        self.s = self.e.s
        self.s.configure("A", **FLAGS, embedding=True)
        self.mid, = self.e.append("A", "source", [
            Message(1, "t", "user", "书店里只剩最后一本。", STAMP, True)])
        self.assertEqual(self.e.vectors.fill(), 1)
        self.e.finish("A", "source")

    def count(self):
        return self.s.db.execute("SELECT count(*) FROM cue_vectors").fetchone()[0]

    def test_order_and_independent_gates(self):
        combine = self.e._combine
        raw = {"b": .76, "a": .72}
        scores = Matches(raw, {"a": 1., "c": .95, "d": .89})
        self.assertEqual(combine(["a"], scores, False), ["a", "b", "c"])
        full = [str(i) for i in range(12)]
        self.assertEqual(combine(full, Matches({}, {"x": 1.}), True), full)
        self.assertFalse(combine([], Matches({}, {"x": .69}), False))
        self.assertEqual(combine([], Matches({}, {"x": .69}), True), ["x"])

    def test_graph_after_raw_and_late_cue_only(self):
        e = self.e
        e.workers.resume(vectors=False)
        self.assertTrue(e.workers.wait(3))
        self.assertEqual(self.count(), 1)
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.client.before = lambda: gate.wait(3)
        self.client.embed = Mock(wraps=self.client.embed)
        e.sync_seconds = .01
        question = "河面上漂着什么"
        first = e.prompt("A", "reader", "n", question, allow_remote=False)
        self.assertFalse(first["items"])
        gate.set()
        late = e.wait("A", "reader")
        self.assertEqual([i["id"] for i in late["items"]], [self.mid])
        self.assertNotIn("纸船", render(late))
        self.client.embed.assert_called_once()

    def test_scope_model_and_deletion(self):
        e = self.e
        self.assertTrue(e.graph.build())
        self.assertEqual(e.vectors.fill(), 1)
        def ids(project="A", **opts):
            return e._combine([], e.vectors.search(project, "河面", **opts), True)
        self.assertEqual(ids(), [self.mid])
        self.assertFalse(ids(exclude="source"))
        self.s.configure("B", recall=True, embedding=True)
        self.assertFalse(ids("B"))
        self.s.share("A", "B", True)
        self.assertEqual(ids("B"), [self.mid])
        self.assertFalse(ids("B", mode="local"))
        self.client.model = "changed"
        self.assertFalse(ids())
        self.client.model = "test"
        self.s.configure("A", **FLAGS, embedding=False)
        self.assertFalse(ids("B"))
        self.s.delete("A", self.mid)
        self.assertEqual(self.count(), 0)

    def test_revoke_during_fill(self):
        self.assertTrue(self.e.graph.build())
        self.client.before = lambda: self.s.configure("A", **FLAGS)
        self.assertEqual(self.e.vectors.fill(), 0)
        self.assertEqual(self.count(), 0)
