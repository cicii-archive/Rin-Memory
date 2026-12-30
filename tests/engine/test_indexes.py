import tempfile
import unittest

from rin2.graph import GraphIndex
from rin2.store import Store, Message
from rin2.vectors import VectorIndex
from rin2.ollama import Unavailable


class FakeVectors:
    def __init__(self):
        self.model = "test"
        self.bad = False
        self.before = lambda: None

    def identity(self, timeout=2):
        return self.model

    def embed(self, texts, timeout=3):
        if self.bad:
            raise Unavailable()
        self.before()
        return [[1., 0.] if "书" in text or "阅读" in text else [0., 1.] for text in texts]


def event(*isrc, cue="纸船", tag="提出纸船计划"):
    return dict(source_ids=[f"m{i}" for i in isrc], cues=[cue], tag=tag)


class IndexCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Store(tmp.name)
        self.addCleanup(self.s.close)
        self.s.configure("A", record=True, recall=True, remote=True, embedding=True)
        self.s.configure("B", record=False, recall=True, remote=True, embedding=True)
        self.client = FakeVectors()
        self.v = VectorIndex(self.s, self.client)
        self.g = GraphIndex(self.s, None)

    def add(self, texts, sid="source", *, start=1, external=True):
        ids = self.s.append_many("A", sid, [Message(i, str(i), "user", text, external=external)
                                for i, text in enumerate(texts, start)])
        self.s.finish("A", sid, "end")
        return ids

    def test_independent_paths_and_model_revision(self):
        one, two = self.add(["书本到货", "纸船延期"])
        self.assertEqual(self.v.search("A", "阅读"), {})
        self.assertFalse(self.s.lexical("A", "阅读"))
        self.assertIn(two, self.s.lexical("A", "纸船"))
        self.client.bad = True
        with self.assertRaises(Unavailable):
            self.v.fill()
        self.assertTrue(self.g.commit(self.g.prepare(), {"events": [event(1)]}))
        self.client.bad = False
        self.assertEqual(self.v.fill(), 2)
        self.assertEqual(list(self.v.search("A", "阅读")), [one])
        self.assertFalse(self.v.search("B", "阅读"))
        self.s.share("A", "B", True)
        self.assertIn(one, self.v.search("B", "阅读"))
        self.client.model = "other"
        self.assertFalse(self.v.search("B", "阅读"))
        self.assertEqual(self.v.fill(), 2)
        self.assertEqual(self.v.fill(), 0)
        self.assertIn(one, self.v.search("A", "阅读"))

    def test_vectors_before_graph_and_rebuild(self):
        ids = self.add(["书本", "还没有到货", "书已收到"])
        self.assertEqual(self.v.fill(), 3)
        self.assertIn(ids[2], self.v.search("A", "阅读"))
        task = self.g.prepare()
        self.assertTrue(self.g.commit(task, {"events": [event(0, 1, 2)]}))
        new_task = self.g.prepare(task.seg)
        self.assertFalse(self.g.commit(task, {"events": []}))
        with self.assertRaises(ValueError):
            self.g.commit(new_task, {"events": [event(8)]})
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM links").fetchone()[0], 3)
        self.assertTrue(self.g.commit(new_task, {"events": [event(0, 1), event(2)]}))
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM links").fetchone()[0], 3)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM events").fetchone()[0], 2)
        self.assertEqual(self.s.get("A", ids[2])["body"], "书已收到")
        self.assertFalse(self.g.prepare())

    def test_only_explicit_context(self):
        first, = self.add(["改成蓝色吗"])
        last, = self.add(["好"], start=2)
        self.g.commit(self.g.prepare(), {"events": [event(0)]})
        task = self.g.prepare()
        self.assertTrue(task.records()[0]["context"])
        with self.assertRaises(ValueError):
            self.g.commit(task, {"events": [event(0)]})
        self.assertTrue(self.g.commit(task, {"events": [event(0, 1)]}))
        self.s.delete("A", first)
        self.assertFalse(self.s.db.execute("SELECT * FROM links").fetchall())
        self.assertFalse(self.g.prepare().context)
        self.assertTrue(self.s.get("A", last))

    def test_shared_exact_code_is_a_temporary_route(self):
        a, = self.add(["起点 TKT675"], "s1")
        b, = self.add(["TKT675 的结果"], "s2")
        c, = self.add(["TKT6750 的结果"], "s3")
        for i, cue in enumerate(["TKT675", "单据 TKT675", "TKT6750"]):
            self.assertTrue(self.g.commit(self.g.prepare(), {"events": [event(0, cue=cue)]}))
        related = self.g.related("A", a, "all", 20)
        self.assertIn(b, related)
        self.assertNotIn(c, related)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM cues").fetchone()[0], 3)
        self.assertEqual(self.g.related("B", a, "all", 20), {})

    def test_revocation_deletion_stale_work(self):
        mid, = self.add(["书本还没收到"])
        task = self.g.prepare()
        def change():
            self.s.configure("A", record=True)
            self.s.configure("A", record=True, recall=True, remote=True, embedding=True)
        self.client.before = change
        self.assertEqual(self.v.fill(), 0)
        self.assertFalse(self.g.commit(task, {"events": [event(0)]}))
        self.client.before = lambda: None
        self.assertEqual(self.v.fill(), 1)
        task = self.g.prepare()
        self.s.delete("A", mid)
        self.assertFalse(self.g.commit(task, {"events": [event(0)]}))
        self.assertFalse(self.v.search("A", "阅读"))
        for table in ("vectors", "messages", "terms", "events", "links", "cues"):
            self.assertFalse(self.s.db.execute("SELECT * FROM " + table).fetchall())

    def test_remote_disabled_per_source(self):
        self.add(["没有外发授权的样例"], external=False)
        self.assertIsNone(self.g.prepare())
        self.assertTrue(self.v.fill())
        self.s.configure("A", record=True, recall=True, embedding=True, remote=False)
        self.add(["项目未同意远程操作"], "s2")
        self.assertFalse(self.g.prepare())
