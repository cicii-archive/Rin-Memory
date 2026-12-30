from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import unittest

from rin2.service import request, ENDPOINT
from rin2.store import Denied, Message
from tests.engine.helpers import lab, stop, wait_closed, inspect_db
from tests.engine.story import Story


class Shared(unittest.TestCase):
    def test_first_use_and_interleaved_writers(self):
        with lab() as (base, home):
            self.assertFalse((home/ENDPOINT).exists())
            for kind in ("tool", "wait", "compact", "end"):
                self.assertFalse(request(home, "A", "unknown", kind))
            self.assertFalse((home/ENDPOINT).exists())
            gate = threading.Barrier(4)

            def write(i):
                ids = []
                p = "AB"[i%2]
                gate.wait(10)
                for j in range(1, 41):
                    message = [asdict(Message(j, str(j), "user", f"样本 {i} 位置 {j}"))]
                    for _ in range(2):
                        reply = request(home,p,"s"+str(i),"append",messages=message)
                        ids.append(reply["instance"])
                request(home,p,"s"+str(i),"end")
                return ids
            with ThreadPoolExecutor(4) as workers:
                instances = set(x for group in workers.map(write, range(4)) for x in group)
            self.assertEqual(len(instances),1)
            with self.assertRaises(Denied):
                request(home,"B","s0","user",nonce="n",text="样本")
            with self.assertRaises(Denied):
                request(home,"A","s0","append",messages=[asdict(Message(2,"2","user","覆盖"))])
            # An existing writer must wait for a competing connection to roll back.
            with sqlite3.connect(home/"codex-v2.sqlite3") as blocker, ThreadPoolExecutor(1) as workers:
                blocker.execute("BEGIN IMMEDIATE")
                job = workers.submit(request,home,"B","s1","append",messages=[
                    asdict(Message(41, "41","user","继续写入"))])
                time.sleep(.075)
                self.assertFalse(job.done())
                blocker.rollback()
                self.assertIn(job.result(timeout=4)["instance"],instances)
            blocker.close()
            stop(home)
            with inspect_db(home) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
                self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],161)
                for i in range(4):
                    data = db.execute("SELECT project,pos,body FROM messages WHERE sid=? AND pos<=40 ORDER BY pos",
                                      ("s"+str(i),)).fetchall()
                    self.assertEqual([tuple(x) for x in data],
                                     [("AB"[i%2], j, f"样本 {i} 位置 {j}") for j in range(1,41)])

    def test_crash_after_ack_and_persistent_revocation(self):
        with lab() as (base, home):
            host = Path(__file__).resolve().parents[2]/"src"/"rin2"/"host.py"
            child = subprocess.Popen([sys.executable,"-I","-B",str(host),"serve",str(home)],
                                     creationflags=subprocess.CREATE_NO_WINDOW, cwd=home)
            story = Story.random()
            try:
                until = time.monotonic()+6
                while not (home/ENDPOINT).exists() and child.poll() is None:
                    if time.monotonic()>until:
                        self.fail("start timeout")
                    time.sleep(.03)
                req = request(home,"A","src","append",messages=[asdict(m) for m in story.source()])
                self.assertEqual(req["pid"],child.pid)
                request(home,"A",None,"share",dst="B",enabled=True)
                request(home,"A",None,"share",dst="B",enabled=False)
                request(home,"A",None,"configure",grants=dict(recall=True))
            finally:
                if child.poll() is None:
                    child.terminate()
                child.wait(5)
            result = request(home,"A","on","user",nonce="n1",text=story.question)
            self.assertNotEqual(result["instance"],req["instance"])
            self.assertTrue(story.check(result["items"], "A","src"))
            self.assertEqual([p["id"] for p in result["items"]], req["ids"])
            self.assertFalse(request(home,"B","blocked","user",nonce="n",text=story.question)["items"])
            with self.assertRaises(Denied):
                request(home,"A","src","append",messages=[asdict(story.source()[0])])
            self.assertEqual(request(home,"A",None,"inspect")["messages"],5)

    def test_idle_cross_window_reset_and_no_new_tool_start(self):
        with lab(idle=.8,segment_idle=.25) as (base, home):
            story = Story.random()
            start = request(home,"A","s","append",messages=[asdict(m) for m in story.source()])
            time.sleep(.5)
            b = request(home,"B","other","user",nonce="t",text=story.question)
            self.assertEqual(start["instance"],b["instance"])
            time.sleep(.5)
            self.assertEqual(request(home,"A",None,"inspect")["instance"],start["instance"])
            first = request(home,"A","a","user",nonce="t",text=story.question)
            self.assertTrue(story.check(first["items"],"A","s"))
            wait_closed(home,4)
            with inspect_db(home) as db:
                self.assertEqual(db.execute("SELECT cause FROM segments LIMIT 1").fetchone()[0],"idle")
            self.assertFalse(request(home,"A","a","tool"))
            self.assertFalse((home/ENDPOINT).exists())
            again = request(home,"A","a","compact")
            self.assertNotEqual(again["instance"],start["instance"])
            self.assertTrue(story.check(again["items"],"A","s"))
            self.assertFalse(request(home,"B","other","compact")["items"])
            self.assertFalse(request(home,"A","a","wait")["items"])

    def test_malformed_endpoint_cold_recovery(self):
        with lab(idle=1) as (_,home):
            (home/ENDPOINT).write_text("{}",encoding="ascii")
            self.assertEqual(request(home,"A","cold","user",nonce="1",text="样本")["items"],[])
            self.assertTrue(request(home,"A",None,"inspect")["instance"])
