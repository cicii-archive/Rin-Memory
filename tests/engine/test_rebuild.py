"""Break the ordering of all derived indices while an old result is in flight."""
from contextlib import closing
import tempfile
import threading
import unittest

from rin2.engine import Engine
from rin2.store import Message,Denied
from tests.engine.test_indexes import FakeVectors, event


class LateModel:
    def __init__(self):
        self.offered=threading.Event()
        self.release=threading.Event()

    def step(self,q,records,timeout):
        chosen=next(r["id"] for r in records if r["text"]=="书已收，尚未验收。")
        self.offered.set()
        if not self.release.wait(5):
            raise TimeoutError()
        return dict(select=[chosen],expand=[])


class RebuildCases(unittest.TestCase):
    def test_order_and_mapping_after_new_physical_segments(self):
        model=LateModel()
        with tempfile.TemporaryDirectory() as tmp,closing(Engine(
                tmp,remote=model,embedder=FakeVectors(),auto_index=False)) as e:
            s=e.s
            s.configure("A",record=True,recall=True,remote=True,embedding=True)
            seed=e.append("A","plan",[Message(1,"t1","user","FOG662 计划寄出。",external=True)])[0]
            e.finish("A","plan")
            receipt,similar=e.append("A","receipt",[
                    Message(1,"u1","user","书已收，尚未验收。",external=True),
                    Message(2,"u2","user","另一组已签字。",external=True)])
            e.finish("A","receipt")
            self.assertTrue(e.graph.commit(e.graph.prepare(),{"events":[event(0,cue="一号")]}))
            old=e.graph.prepare()
            self.assertTrue(e.graph.commit(old,{"events":[event(0,cue="一号"),event(1,cue="二号")]}))
            self.assertEqual(e.vectors.fill(),3)
            first=e.prompt("A","reader","n1","FOG662",strategy="literal",allow_remote=True)
            self.assertEqual([p["id"] for p in first["items"]],[seed])
            try:
                self.assertTrue(model.offered.wait(2))
                history=e.delivery.history("A","reader")
                before=s.db.execute("SELECT rowid FROM vectors WHERE mid=?",(receipt,)).fetchone()[0]
                stale=e.graph.prepare(old.seg)
                with s.write() as db:
                    # Split in the disposable database only. Reuse neither event IDs nor vector rowids.
                    db.execute("DELETE FROM events WHERE seg=?",(old.seg,))
                    db.execute("""UPDATE segments SET last_pos=1,size=?,ready=0,revision=revision+1
                                  WHERE seg=?""",(len("书已收，尚未验收。"),old.seg))
                    new=db.execute("""INSERT INTO segments(sid,first_pos,last_pos,size,touched,cause)
                        VALUES('receipt',2,2,?,?,'end')""",(len("另一组已签字。"),s.clock())).lastrowid
                    db.execute("UPDATE messages SET seg=? WHERE mid=?",(new,similar))
                    vectors=db.execute("SELECT rowid,mid,model,data FROM vectors ORDER BY rowid DESC").fetchall()
                    db.execute("DELETE FROM vectors")
                    db.executemany("INSERT INTO vectors(rowid,mid,model,data) VALUES(?,?,?,?)",
                                   [(i,*r[1:]) for i,r in enumerate(vectors,100)])
                self.assertFalse(e.graph.commit(stale,{"events":[]}))
                self.assertTrue(e.graph.commit(e.graph.prepare(old.seg),{"events":[event(0,cue="二号")]}))
                self.assertTrue(e.graph.commit(e.graph.prepare(new),{"events":[event(1,cue="一号")]}))
                routes=e.graph.related("A",seed,"all",20)
                self.assertIn(similar,routes)
                self.assertNotIn(receipt,routes)
                self.assertNotEqual(before,s.db.execute(
                    "SELECT rowid FROM vectors WHERE mid=?",(receipt,)).fetchone()[0])
                self.assertEqual(list(e.vectors.search("A","阅读")),[receipt])
                self.assertEqual(e.delivery.history("A","reader"),history)
                self.assertFalse(e.tool("A","reader")["items"])
            finally:
                model.release.set()
            result=e.wait("A","reader")
            self.assertEqual([(r["id"],r["text"]) for r in result["items"]],
                             [(receipt,"书已收，尚未验收。")])
            self.assertEqual(s.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_deleted_or_missing_positions_remain_visible_as_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(Engine(tmp,auto_index=False,remote=LateModel())) as e:
                e.s.configure("A",record=True,recall=True,remote=True)
                ids=e.append("A","source",[
                    Message(1,"t1","user","BAY68 的要求",external=True),
                    Message(2,"t2","user","撤销其中一项",external=True),
                    Message(3,"t3","user","另有一项保留",external=True),
                    Message(10**9,"t4","user","SAGE17 尚未核实",external=True)])
                e.finish("A","source")
                self.assertEqual(e.s.db.execute("SELECT count(*) FROM gaps").fetchone()[0],2)
                e.s.delete("A",ids[1])
                self.assertTrue(e.graph.prepare().records()[1]["gap_before"])
            with closing(Engine(tmp,auto_index=False)) as e:
                for sid,q in (("r","BAY68"),("t","SAGE17")):
                    result=e.prompt("A",sid,"n",q)
                    self.assertTrue(result["items"] and result["more"])
                    self.assertNotIn(ids[1],str(result))
                self.assertIsNone(e.s.neighbor("A",ids[0],1))
                with self.assertRaises(Denied):
                    e.append("A","source",[Message(2,"t2","user","撤销其中一项")])
