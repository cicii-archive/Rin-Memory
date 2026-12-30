from contextlib import closing
import runpy
import sys
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from rin2.approval import allowed
from rin2.deepseek import Offline
from rin2.delivery import render
from rin2.follow import LPlus
from rin2.service import request, Service, profile
from rin2 import host
from pathlib import Path
from rin2.store import Message
from tests.engine.helpers import lab, inspect_db

HOST = Path(host.__file__).resolve()

FLAGS = dict(record=True, recall=True, remote=True)
LINES = ["活动 MAPLE1234 对应交接编号 BOX917。", "BOX917 交付 PDF。"]
QUESTIONS = ["MAPLE1234", "那最终是什么？"]
STAMP = "2026-01-01T10:00:00Z"


class Remote:
    def __init__(self):
        self.calls = []
        self.graphs = []
        self.block = threading.Event()
        self.block.set()
        self.select = True
        self.bad = False

    def step(self, question, records, *, timeout):
        self.calls.append([question, records])
        self.block.wait(min(timeout, 3))
        ids = [r["id"] for r in records if r["text"]==LINES[1]]
        return {"select":["bogus"] if self.bad else ids if self.select or "history_only" in question else [],"expand":[]}

    def build(self, records):
        self.graphs.append(records)
        cue = "BOX917" if "BOX917" in records[-1]["text"] else "VISTA678"
        return {"events":[{"source_ids":[records[-1]["id"]],"tag":"项目","cues":[cue]}]}


def settle(engine):
    with engine.signal:
        assert engine.signal.wait_for(lambda:not engine.futures, 4)
    assert engine.workers.wait(4)


def pair(engine, remote):
    ids = []
    for i,body in enumerate(LINES):
        sid = "w"+str(i)
        ids += engine.append("A",sid,[Message(1,"t","user",body,STAMP,True)])
        engine.finish("A",sid)
        if not engine.auto_index:
            engine.graph.build()
    settle(engine)
    return ids


class Acceptance(unittest.TestCase):
    def test_host_followup(self):
        # Execute the shipping host entry. Only the direct HTTPS client is replaced.
        with lab(grants={"A":FLAGS,"B":{}}) as (_,home):
            fake=Remote()
            fake.select=False
            (home/"profile.json").write_text(json.dumps(dict(profile(home),official=True)),"utf8")
            with patch("rin2.deepseek.DeepSeek",return_value=fake), patch.object(
                    sys,"argv",[str(HOST),"serve",str(home)]),patch.object(sys,"path",sys.path.copy()):
                server=threading.Thread(target=runpy.run_path,args=(str(HOST),),kwargs={"run_name":"__main__"})
                server.start()
                try:
                    def until(ok):
                        for _ in range(300):
                            if ok():
                                return
                            time.sleep(.01)
                        self.fail("service not ready")
                    until((home/"endpoint.json").exists)
                    for i,text in enumerate(LINES):
                        request(home,"A","w"+str(i),"append",messages=[vars(Message(1,"t","user",text,STAMP,True))])
                        request(home,"A","w"+str(i),"end")
                    until(lambda:len(fake.graphs)==2 and not request(home,"A",None,"inspect")["busy"])
                    def ask(n):
                        return request(home,"A","r","user",nonce=str(n),text=QUESTIONS[n],allow_remote=True)
                    self.assertEqual([r["text"] for r in ask(0)["items"]],LINES[:1])
                    until(lambda:not request(home,"A",None,"inspect")["busy"])
                    self.assertFalse(ask(1)["items"])
                    found=request(home,"A","r","wait")
                    self.assertEqual([r["text"] for r in found["items"]],LINES[1:])
                    self.assertEqual(request(home,"A","r","wait")["status"],"already_waited")
                    self.assertEqual(len(fake.calls),2)
                    self.assertIn("history_only",fake.calls[-1][0])
                finally:
                    request(home,"A",None,"stop")
                    server.join(5)
                    self.assertFalse(server.is_alive())

    def test_default_host_budgets_and_no_seed(self):
        with lab() as (_,home):
            def get(entry, **kw):
                return request(home,"A","reader",entry,**kw)
            get("user",text="XYZ908",nonce="0")
            start=time.monotonic()
            self.assertEqual(get("wait")["status"],"empty")
            self.assertLess(time.monotonic()-start,1)
            self.assertEqual(get("wait")["status"],"already_waited")
            for j in range(12):
                request(home,"A","source"+str(j),"append",messages=[
                    vars(Message(1,"t","user","CODE882 "+str(j)+"样"*400))])
            replies=[get("user",text="CODE882",nonce="1"),get("wait")]
            replies.extend(get("compact") for _ in range(10))
            sizes=[len(render(x).encode()) for x in replies]
            self.assertTrue(sum(sizes) <= 7200 and 2400 < max(sizes) <= 4800)
            self.assertLessEqual(max(len(x["items"]) for x in replies),5)
            with inspect_db(home) as db:
                self.assertEqual(db.execute("SELECT spent FROM sessions WHERE sid='reader'").fetchone()[0],
                                 sum(sizes))

    def test_actual_bodies_and_epochs(self):
        with tempfile.TemporaryDirectory() as tmp, closing(
                LPlus(tmp,automatic=True,auto_index=False,remote=Remote())) as e:
            e.s.configure("A",**FLAGS)
            ids=pair(e,e.graph.client)
            fake=e.graph.client
            epoch=e.s.policy("A")["epoch"]
            unsafe=["离线 MAPLE1234","不要外发 MAPLE1234","MAPLE1234 同事家住紫苑巷",
                    "活动 MAPLE1234，sk-abcdefghijkl","活动 MAPLE1234 工具日志","MAPLE1234 附件"]
            for i,text in enumerate(unsafe):
                self.assertFalse(allowed(text,"graph"))
                e.prompt("A","deny"+str(i),"1",text,allow_remote=True,approved_epoch=epoch)
            self.assertFalse(fake.calls)
            e.append("A","mix",[Message(1,"t","user","第三方禁止外发"),
                                Message(2,"t2","user","项目 VISTA678 交付 PDF。",STAMP,True)])
            e.finish("A","mix")
            e.graph.build()
            self.assertEqual(len(fake.graphs),3)
            self.assertNotIn("第三方",str(fake.graphs))
            for q in ("只按本轮 MAPLE1234","拒查 MAPLE1234"):
                self.assertFalse(e.prompt("A","r",q[-1]+str(len(q)),q,allow_remote=True,approved_epoch=epoch)["items"])
            fake.bad=True
            e.prompt("A","r","bad","MAPLE1234",allow_remote=True,approved_epoch=epoch)
            self.assertEqual(e.wait("A","r")["status"],"unavailable")
            self.assertEqual(len(fake.calls),1)
            self.assertEqual({r["text"] for r in fake.calls[0][1]},set(LINES))
            fake.bad=False
            fake.block.clear()
            e.prompt("A","r2","race","MAPLE1234",allow_remote=True,approved_epoch=epoch)
            for _ in range(100):
                if len(fake.calls)==2:
                    break
                time.sleep(.01)
            self.assertEqual(len(fake.calls),2)
            e.s.configure("A",recall=True)
            fake.block.set()
            settle(e)
            self.assertFalse(e.tool("A","r2")["items"])
            e.s.configure("A",**FLAGS)
            e.prompt("A","r3","new","MAPLE1234",allow_remote=True,approved_epoch=e.s.policy("A")["epoch"])
            settle(e)
            self.assertEqual(len(fake.calls),2)
            self.assertFalse(e.graph.prepare(1))

    def test_timeout_and_deadline(self):
        with tempfile.TemporaryDirectory() as tmp, closing(
                LPlus(tmp,auto_index=False,remote=Remote(),search_seconds=.08,wait_seconds=.03)) as e:
            e.s.configure("A",**FLAGS)
            pair(e,e.graph.client)
            fake=e.graph.client
            fake.block.clear()
            first=e.prompt("A","r","1",QUESTIONS[0],allow_remote=True)
            self.assertTrue(first["inform"])
            self.assertEqual(e.wait("A","r")["status"],"timeout")
            self.assertEqual(e.wait("A","r")["status"],"already_waited")
            settle(e)
            self.assertFalse(e.tool("A","r")["items"])
            self.assertEqual(len(fake.calls),1)

    def test_offline_lanes(self):
        with lab(port=1,grants={"A":dict(FLAGS,embedding=True),"B":{}}) as (_,home):
            with patch("rin2.deepseek.DeepSeek._request",side_effect=Offline("down")):
                with closing(Service(home,dict(profile(home),official=True))) as s:
                    pair(s.engine,None)
                    self.assertEqual(set(s.engine.workers.errors),{"graph","vectors"})
                    self.assertTrue(s.engine.prompt("A","r","t","MAPLE1234")["items"])
                    self.assertFalse(s.engine.prompt("B","blocked","t","MAPLE1234")["items"])
