import tempfile
import unittest

from rin2.engine import Engine
from rin2.delivery import Budget
from rin2.store import Message, Denied
from tests.engine.story import Story


class RandomStory(unittest.TestCase):
    def test_restart_open_closed_cross_and_revoke(self):
        for _ in range(3):
            story = Story.random()
            with tempfile.TemporaryDirectory() as home:
                e = Engine(home)
                try:
                    e.s.configure("A", record=True, recall=True)
                    e.s.configure("B", recall=True)
                    mids = e.append("A", "author", story.source())
                    self.assertEqual(len(set(mids)), 5)
                    e.finish("A", "author")
                finally:
                    e.close()
                e = Engine(home)
                try:
                    e.s.configure("A", recall=True)
                    for project, sid, allowed in [("A","on",True),("A","off",False),
                                                  ("B","blocked",False),("B","shared",True),
                                                  ("B","revoked",False)]:
                        if sid == "off":
                            e.s.configure("A")
                        if sid == "blocked":
                            e.s.configure("A", recall=True)
                        if sid in ("shared","revoked"):
                            e.s.share("A","B",allowed)
                        first = e.prompt(project, sid, "1", story.question)
                        more = e.wait(project, sid)
                        self.assertEqual(story.check(first["items"],"A","author"), allowed)
                        self.assertFalse(more["items"])
                        if not allowed:
                            self.assertFalse(first["items"])
                            self.assertFalse(e.s.db.execute(
                                "SELECT * FROM active WHERE sid=?", (sid,)).fetchall())
                        self.assertEqual(bool(e.delivery.history(project,sid)), allowed)
                        self.assertEqual(e.s.db.execute("SELECT count(*) FROM messages").fetchone()[0], 5)
                    self.assertFalse(e.delivery.history("B","shared"))
                    self.assertFalse(e.compact("B","shared")["items"])
                    self.assertFalse(e.compact("A","on")["items"])
                finally:
                    e.close()

    def test_pointer_and_span_stability_across_resegmentation(self):
        class Model:
            def build(self, records):
                return {"events": [{"source_ids":["m0","m1","m2"],"cues":["造纸"],"tag":"样品"}]}
        with tempfile.TemporaryDirectory() as home:
            e = Engine(home, auto_index=False, remote=Model(), budget=Budget(excerpt=7))
            try:
                s = e.s
                s.configure("A", record=True, recall=True, remote=True)
                ids = e.append("A","src",[Message(i, str(i),"user",body,external=True)
                        for i, body in enumerate(("一月记录归档样本较长","二月记录归档样本较长","PINE73 样品还没有签收，最终结果待定。"),1)])
                e.finish("A","src")
                self.assertTrue(e.graph.build())
                first = e.prompt("A","reader","n","PINE73")
                piece, = first["items"]
                self.assertEqual(piece["id"],ids[2])
                old = e.graph.prepare(1)
                self.assertTrue(e.graph.commit(old, {"events":[
                    {"source_ids":["m0","m1"],"cues":["造纸"],"tag":"一二月样品"},
                    {"source_ids":["m2"],"cues":["纸船"],"tag":"尚未签收"}]}))
                self.assertFalse(e.graph.commit(old,{"events":[]}))
                self.assertEqual(s.get("A",ids[2])["body"][slice(*piece["span"])],piece["text"])
                nxt, = e.wait("A","reader")["items"]
                self.assertEqual(nxt["id"],piece["id"])
                self.assertLessEqual(piece["span"][1],nxt["span"][0])
                self.assertEqual(e.compact("A","reader")["items"],[piece])
                self.assertEqual(len(e.delivery.history("A","reader")),3)
                s.delete("A",ids[2])
                self.assertFalse(e.delivery.history("A","reader"))
                self.assertFalse(e.compact("A","reader")["items"])
                with self.assertRaises(Denied):
                    e.append("A","src",[Message(3,"3","user","PINE73 替换正文")])
            finally:
                e.close()
