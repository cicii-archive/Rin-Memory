"""Temporary physical directories and a fake transport. Never contact a model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rin2 import adapter, roots, service
from rin2.store import Denied, Message
from tests.integration.test_chat_scope import STAMP, FLAGS


class Trees(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        self.original = self.path/"A"
        self.original.mkdir()
        self.one = self.path/"示例 1"/"Rin"
        self.two = self.path/"示例 2"/"rIN"
        for root in (self.one, self.two):
            (root/"P"/"src").mkdir(parents=True)
            (root/"Q").mkdir()
        self.home = service.initialize(self.path/"private", {"A":(self.original, FLAGS)})
        roots.setup(self.home)
        (self.path/"sessions").mkdir()
        cfg = dict(service.profile(self.home), automatic=True, codex_home=str(self.path), rin_roots=True)
        (self.home/service.PROFILE).write_text(json.dumps(cfg), encoding="utf8")
        self.svc = service.Service(self.home, cfg)
        self.addCleanup(self.svc.close)
        self.svc.engine.auto_index = False
        self.s = self.svc.s
        for name in ("rin2.adapter.request", "rin2.capture.request"):
            self.enterContext(patch(name, self.send))

    def send(self, h, project, sid, event, **kwargs):
        return self.svc.dispatch(dict(event=event, project=project, sid=sid, **kwargs))

    def turn(self, cwd, sid, tid, text):
        log = self.path/"sessions"/("log-"+sid+".jsonl")
        if not log.exists():
            log.write_text(json.dumps(dict(type="session_meta",payload=dict(id=sid,cwd=str(cwd))))+"\n")
        def call(name, **extras):
            cfg = service.profile(self.home)
            event = dict(hook_event_name=name,session_id=sid,turn_id=tid,cwd=str(cwd),
                         transcript_path=str(log), **extras)
            with chdir(cwd):
                project = adapter.workspace(self.home,cfg,event)
                return adapter.hook(self.home,cfg,project,event)[1]
        output = call("UserPromptSubmit",prompt=text)
        item = dict(type="UserMessage",id=tid,content=[dict(type="text",text=text)])
        row = dict(type="event_msg",timestamp=STAMP,payload=dict(type="item_completed",
                   thread_id=sid,turn_id=tid,item=item))
        with log.open("a", encoding="utf8") as f:
            f.write(json.dumps(row)+"\n")
        call("Stop")
        return output

    def grant(self, root, choice="local"):
        roots.decide(self.home,roots.identity(root),choice)

    def register(self, path):
        return roots.register(self.home,roots.locate(path),create=True)

    def test_physical_path(self):
        p = self.one/"P"
        inner = p/"Rin"
        inner.mkdir()
        self.assertEqual(roots.locate(inner),(self.one,p))
        self.assertEqual(roots.locate(p/"src"),(self.one,p))
        self.assertEqual(roots.locate(self.two),(self.two,self.two))
        for name in ("Rin-Memory","Ringo","MyRin"):
            other = self.path/name
            other.mkdir()
            self.assertIsNone(roots.locate(other))
        file = p/"foo"
        file.touch()
        for bad in (file, Path("Rin"), self.one/"none", self.original):
            self.assertIsNone(roots.locate(bad))

    def test_unknown_and_declined(self):
        with patch("rin2.roots.prompt") as ask:
            with self.assertRaises(Denied):
                self.turn(self.one/"P","new","t1","before")
            ask.assert_called_once_with(self.home,self.one)
            self.grant(self.one,"deny")
            with self.assertRaises(Denied):
                self.turn(self.one/"Q","next","t2","after")
            self.assertEqual(ask.call_count,1)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM sessions").fetchone()[0],0)
        self.assertFalse(list(self.home.glob("capture-*.json")))

    def test_different_root_and_revocation(self):
        self.grant(self.one)
        p = self.register(self.one/"P")
        self.assertIsNone(self.register(self.two/"P"))
        self.grant(self.two,"remote")
        q = self.register(self.two/"P")
        self.assertNotEqual(p,q)
        self.assertTrue(self.s.policy(q)["remote"])
        self.assertFalse(self.s.policy(p)["remote"])
        self.assertEqual(set(self.s.sources(p)), {p,q,"A"})
        self.assertEqual(self.s.sources(p,"local"), [p])
        self.assertEqual(set(self.s.sources("A")), {p,q,"A"})
        mid, = self.svc.engine.append(p,"demo",[Message(1,"x","user","MAPLE935",STAMP)])
        self.assertTrue(self.s.get(q,mid))
        self.grant(self.one,"deny")
        self.assertIsNone(self.s.get(q,mid))
        self.assertIsNone(self.s.get("A",mid))
        with self.assertRaises(Denied):
            self.send(self.home,p,"demo","wait")
        self.assertEqual(self.s.policy("A")["epoch"],1)
        self.assertIn(q,self.s.sources("A"))

    def test_registration_race(self):
        self.grant(self.one)
        paths = [self.one/"P",self.one/"Q",self.one/"P"/"src"]*3
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(self.register,paths))
        self.assertEqual(len(set(ids)),2)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM shares").fetchone()[0],6)
        self.assertEqual(ids[0],ids[2])

    def test_base_controls_without_legacy(self):
        # Fail on any first-generation import, even if the full checkout is installed.
        with patch.dict("sys.modules", {"archive": None, "rawlog": None, "privacy": None}):
            a = self.original
            self.turn(a, "base1", "b1", "CEDAR821 的颜色是绿色。")
            result = self.turn(a, "base2", "b2", "CEDAR821")
            self.assertTrue(any("绿色" in x["text"] for x in result["items"]))
            self.turn(a, "base1", "b3", "暂停记录")
            roots.setup(self.home, base_projects=["A"])
            self.assertEqual(roots.controls(self.home, "A", False, False), (1, 0))
            self.turn(a, "base2", "b4", "HIDDEN123")
            self.grant(self.one)
            self.turn(self.one/"P", "child", "c1", "VISIBLE123")
            self.turn(a, "base1", "b5", "恢复记录")
            self.turn(a, "base2", "b6", "请不要记录 VETO123")
            self.turn(a, "base2", "b7", "GOOD123")
            self.turn(a, "base1", "b8", "GOOD456")
            self.assertEqual({r[0] for r in self.s.db.execute("SELECT turn FROM messages")},
                             {"b1", "b2", "c1", "b7", "b8"})
            self.assertFalse((a/"archive").exists())
            self.assertFalse(roots.enabled(self.s.db, "A"))

    def test_upgrade_requires_base_controls_and_never_backfills(self):
        cfg = service.profile(self.home)
        del cfg["legacy_controls"]
        cfg["rin_roots"] = False
        (self.home/service.PROFILE).write_text(json.dumps(cfg), encoding="utf8")
        with self.s.db:
            self.s.db.execute("DELETE FROM rin_projects WHERE project='A'")
        with self.assertRaises(Denied):
            self.turn(self.original, "old", "t1", "PAUSED123")
        self.assertFalse(list(self.home.glob("capture-*.json")))
        # The host can still log a turn after its hook failed.
        item = dict(type="UserMessage", id="t1", content=[dict(type="text", text="PAUSED123")])
        row = dict(type="event_msg", timestamp=STAMP, payload=dict(
            type="item_completed", thread_id="old", turn_id="t1", item=item))
        with (self.path/"sessions"/"log-old.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps(row)+"\n")
        roots.setup(self.home, base_projects=cfg["roots"])
        self.turn(self.original, "old", "t2", "FRESH123")
        self.assertEqual([r[0] for r in self.s.db.execute("SELECT body FROM messages")], ["FRESH123"])

    def test_legacy_opt_in_never_falls_back(self):
        cfg = service.profile(self.home)
        self.assertIs(cfg["legacy_controls"], False)
        for value in ("false", True):
            cfg["legacy_controls"] = value
            (self.home/service.PROFILE).write_text(json.dumps(cfg), encoding="utf8")
            with patch.dict("sys.modules", {"rawlog": None}), self.assertRaises(Denied):
                self.turn(self.original, "base", "t1", "NOTRECORDED")
        self.assertFalse(list(self.home.glob("capture-*.json")))
        self.assertFalse((self.original/"archive").exists())
        self.grant(self.one)
        self.turn(self.one/"P", "child", "c1", "LOCAL123")
        self.assertEqual([r[0] for r in self.s.db.execute("SELECT body FROM messages")], ["LOCAL123"])

    def test_capture_and_recall(self):
        self.grant(self.one)
        a,b = self.one/"P"/"src",self.one/"Q"
        self.turn(a,"s1","t1","MAPLE7234 的颜色是黄色。")
        out = self.turn(b,"s2","t2","MAPLE7234")
        self.assertTrue(any("黄色" in x["text"] for x in out["items"]),out)
        self.turn(a,"s1","t3","暂停记录")
        self.turn(a,"s1","t4","PAUSED1234")
        self.turn(b,"s2","t5","NORMAL1234")
        self.turn(a,"s1","t6","恢复记录")
        self.turn(a,"s1","t7","不要记录 VETO456")
        self.turn(a,"s1","t8","GOOD5678")
        rows = list(self.s.db.execute("SELECT body,external FROM messages"))
        self.assertEqual([r[0] for r in rows],["MAPLE7234 的颜色是黄色。","MAPLE7234","NORMAL1234","GOOD5678"])
        self.assertFalse(any(r[1] for r in rows))
        self.assertFalse(list(self.one.rglob("archive")))

    def test_offline_isolation(self):
        self.grant(self.one,"remote")
        self.turn(self.one/"P","s1","t1","仅限本地，离线。")
        self.turn(self.one/"Q","s2","t2","桌上的纸船是蓝色的")
        self.assertTrue(roots.offline_marker(self.home,"s1").exists())
        self.assertFalse(roots.offline_marker(self.home,"s2").exists())
        self.assertEqual([r[0] for r in self.s.db.execute("SELECT external FROM messages ORDER BY rid")],[0,1])

    def test_recreated_folder(self):
        old = roots.identity(self.one)
        self.grant(self.one)
        self.one.rename(self.one.with_name("old"))
        self.one.mkdir()
        self.assertNotEqual(roots.identity(self.one),old)
        self.assertIsNone(self.register(self.one))

    def test_unverified_origin_cannot_prompt_or_join(self):
        header = dict(type="session_meta",payload=dict(id="bad",cwd=str(self.original)))
        (self.path/"sessions"/"log-bad.jsonl").write_text(json.dumps(header)+"\n")
        with patch("rin2.roots.prompt") as ask:
            with self.assertRaises(Denied):
                self.turn(self.one/"P","bad","t1","hello")
            ask.assert_not_called()
            self.grant(self.one)
            with self.assertRaises(Denied):
                self.turn(self.one/"Q","bad","t2","again")
        self.assertEqual([tuple(r) for r in self.s.db.execute("SELECT project,token FROM rin_projects")],
                         [("A", None)])

    def test_local_query_and_no_retroactive_capture(self):
        self.grant(self.one)
        a, b = self.one/"P",self.one/"Q"
        self.turn(a,"sender","t1","MOON456 的花瓣是白色的")
        out=self.turn(b,"reader","t2","仅限本项目 MOON456")
        self.assertFalse(out["items"])
        self.grant(self.one,"deny")
        with (self.path/"sessions"/"log-sender.jsonl").open("a") as log:
            item=dict(type="UserMessage",id="skipped",content=[dict(type="text",text="BEFORE123")])
            log.write(json.dumps(dict(type="event_msg",timestamp=STAMP,payload=dict(
                type="item_completed",thread_id="sender",turn_id="t3",item=item)))+"\n")
        self.grant(self.one,"ask")
        self.grant(self.one)
        self.turn(a,"sender","t4","AFTER456")
        self.assertEqual([r[0] for r in self.s.db.execute(
            "SELECT body FROM messages WHERE sid='sender' ORDER BY pos")],
            ["MOON456 的花瓣是白色的","AFTER456"])

    def test_original_export_approval_survives_new_projects(self):
        from rin2.approval import approved
        mid,=self.svc.engine.append("A","first",[Message(1,"t1","user","书桌上的蓝花",STAMP,True)])
        self.grant(self.two)
        p=self.register(self.two/"Q")
        self.assertTrue(approved(self.s,self.s.get(p,mid),"graph"))
        self.grant(self.two,"deny")
        self.assertTrue(approved(self.s,self.s.get("A",mid),"graph"))
