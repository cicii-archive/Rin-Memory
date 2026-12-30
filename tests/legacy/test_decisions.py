"""Synthetic sources only. Test judgment separately from retrieval and CLI storage."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import archive
import decisions
import rawlog
import rin
from decision_rules import resolve


class RuleTests(unittest.TestCase):
    @staticmethod
    def row(key, kind, *parents, day='2020-01-01', present=True):
        return dict(id=key,kind=kind,parents=list(parents),event=day,effective=day,
                    available=present)

    def test_parallel_updates_need_explicit_resolution(self):
        a = self.row('a','set')
        b = self.row('b','update','a')
        c = self.row('c','correct','a',day='2020-01-02')
        d = self.row('d','update','b','c',day='2020-01-03')
        self.assertEqual(resolve([c,b,a],'2020-01-02'),('conflict',['b','c']))
        self.assertEqual(resolve([d,c,b,a],'2020-01-03'),('active',['d']))
        self.assertEqual(resolve([d,c,b,a],'2020-01-01'),('active',['b']))
        self.assertEqual(resolve([d,c,b,a],'2020-01-03',True),('first',['a']))
        self.assertEqual(resolve([d,c,a],'2020-01-03'),('missing',[]))

    def test_tie_and_deleted_evidence(self):
        a = self.row('a','set')
        b = self.row('b','set')
        lost = self.row('c','update','a',present=False)
        for first in (True,False):
            self.assertEqual(resolve([b,a],'2020-01-01',first),('conflict',['a','b']))
        self.assertEqual(resolve([a,lost],'2020-01-01'),('missing',[]))
        self.assertEqual(resolve([a,lost],'2020-01-01',True),('first',['a']))


class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.parser = rin.cli()
        with archive.connect(self.home,True) as db:
            for sid in ('A','B'):
                db.execute('INSERT INTO sessions(sid,dt) VALUES(?,?)',(sid,'2020-01-01'))
            db.executemany('INSERT INTO messages VALUES(?,?,?,?,NULL)',[
                ('A',1,'用户','周会地点定在北楼。'),
                ('A',2,'Rin','我提议改到南楼。'),
                ('A',3,'用户','再加一条，带纸笔。'),
                ('A',4,'用户','取消固定安排。'),
                ('B',1,'用户','从周五起改到西楼。'),
                ('B',2,'用户','刚才说错了，应为东楼。'),
                ('B',3,'用户','暂定在礼堂。'),
                ('B',4,'用户','本次确认在小花园。'),
                ('B',5,'用户','隐私示例'),
                ('B',6,'用户','请别保存这次选择。')])
            archive.save_note(db,'old','回望','2020-02-20','回忆那次去北楼','A',1,1)
            rawlog.tables(db)
            self.sid = rawlog.thread(db,'Work','test-session')['sid']
            rawlog.append(db,self.sid,[rawlog.Line(str(i),str(i),None,'用户','work',s)
                                       for i,s in enumerate(['以后改在北门。','隐私示例'],1)])

    def call(self,*args):
        return rin.run(self.parser.parse_args(['--home',str(self.home),*args]))

    def mark(self,ref,kind='set',parents=(),event='2020-01-01',effective=None,topic='周会地点',
             privacy='ordinary',flags=('--verified',)):
        data = dict(topic=topic,source=ref if ref.startswith('raw/') else 'message/'+ref,
                    kind=kind,event=event,effective=effective or event,
                    parents=list(parents),privacy=privacy)
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))
        with stdin,patch('sys.stdin',stdin):
            return self.call('mark',*flags).split()[1]

    def current(self,*args):
        return self.call('resolve','周会地点',*args)

    def test_no_write_on_read_or_unverified(self):
        old = (self.home/'rin.sqlite').read_bytes()
        self.assertEqual(self.current(),decisions.UNKNOWN)
        with self.assertRaises(ValueError):
            self.mark('A/M01',flags=())
        self.assertEqual((self.home/'rin.sqlite').read_bytes(),old)
        with self.assertRaises(ValueError):
            self.call('--meter','0/900','mark','--verified')

    def test_current_first_at_history_and_add(self):
        a = self.mark('A/M01')
        self.assertEqual(a,self.mark('A/1'))
        self.mark('A/M02','propose')
        self.mark('A/M03','add',[a])
        b = self.mark('B/M01','update',[a],'2020-01-02','2020-01-10')
        self.assertNotIn('西楼',self.current('--history','--at','2020-01-01'))
        before = self.current('--at','2020-01-09')
        self.assertIn('北楼',before)
        self.assertIn('纸笔',before)
        self.assertNotIn('西楼',before)
        self.assertNotIn('南楼',before)
        out = self.current('--at','2020-01-10')
        self.assertIn('西楼',out)
        self.assertNotIn('纸笔',out)
        self.assertIn('北楼',self.current('--first'))
        self.assertEqual(self.current(),self.call('resolve','--id',a))
        hist = self.current('--history')
        for text in ('事件2020-01-02','生效2020-01-10','标注',a,b):
            self.assertIn(text,hist)
        self.assertIn('旧版',self.call('search','北楼','--kind','note','--check'))
        self.assertIn('建议',self.call('search','南楼','--kind','message','--check'))

    def test_branches_correction_and_revocation(self):
        a = self.mark('A/1')
        b = self.mark('B/1','update',[a])
        c = self.mark('B/2','correct',[a],'2020-01-02')
        conflict = self.current()
        self.assertTrue(conflict.startswith('冲突待核'))
        self.assertIn(b,conflict)
        self.assertIn(c,conflict)
        d = self.mark('B/4','update',[c,b],'2020-01-03')
        self.assertIn('小花园',self.current())
        self.mark('A/4','revoke',[d],'2020-01-04')
        result = self.current()
        self.assertTrue(result.startswith('已撤销'))
        self.assertNotIn('小花园',result)

    def test_explicit_correction_keeps_recorded_history(self):
        a = self.mark('A/1')
        self.mark('B/2','correct',[a],'2020-01-05','2020-01-01')
        self.assertIn('纠正',self.current())
        self.assertIn('北楼',self.current('--at','2020-01-04'))
        self.assertNotIn('北楼',self.current())
        self.assertIn('北楼',self.current('--first'))

    def test_speaker_source_and_relationship_guards(self):
        with self.assertRaises(ValueError):
            self.mark('A/2')
        p = self.mark('A/2','propose')
        self.assertIn('未确认',self.current())
        a = self.mark('A/1',event='2020-01-03')
        for params in (dict(parents=[a],topic='不同事项'),dict(parents=[a,a]),
                       dict(parents=[p]),dict(parents=[a],event='2020-01-02'),
                       dict(parents=[]),dict(parents=['missing'])):
            with self.subTest(params=params),self.assertRaises(ValueError):
                self.mark('B/1','update',**params)
        with self.assertRaises(ValueError):
            self.mark('A/1','propose')
        with self.assertRaises(ValueError):
            self.mark('A/9')
        with self.assertRaises(ValueError):
            self.mark('B/5',privacy='sensitive')
        with self.assertRaises(ValueError):
            self.mark('B/6',privacy='sensitive',flags=('--verified','--confirmed'))

    def test_raw_adhoc_forget_cannot_revive(self):
        a = self.mark('A/1')
        with self.assertRaises(ValueError):
            self.mark(f'raw/{self.sid}/2')
        self.mark(f'raw/{self.sid}/1','update',[a])
        self.assertIn('北门',self.current())
        self.assertIn('有效',self.call('raw','search','北门','--check'))
        self.call('raw','forget',self.sid,'1','--confirm')
        out = self.current()
        self.assertIn('依据缺失',out)
        self.assertNotIn('北楼',out)
        hist = self.current('--history')
        self.assertNotIn(self.sid,hist)
        self.assertNotIn('北门',hist)

    def test_session_delete_and_reimport_does_not_reattach(self):
        a = self.mark('A/1')
        self.mark('B/1','update',[a])
        with archive.connect(self.home,True,existing=True) as db:
            db.execute("DELETE FROM sessions WHERE sid='B'")
            db.execute("INSERT INTO sessions(sid) VALUES('B')")
            db.execute("INSERT INTO messages VALUES('B',1,'用户','占位',NULL)")
        self.assertIn('依据缺失',self.current())
        self.assertNotIn('占位',self.current('--history'))

    def test_meter_and_paging(self):
        a = self.mark('A/1')
        for ref in ('B/1','B/2','B/3','B/4'):
            self.mark(ref,'update',[a])
        out = self.call('--meter','0/192','resolve','周会地点')
        self.assertLessEqual(len(out.encode())+1,192)
        self.assertTrue(out.endswith(f'[{len(out.encode())+1:03d}/192]'))
        self.assertIn('续 --offset',out)
        self.assertIn('冲突待核',self.current('--offset','1'))

    def test_hybrid_hit_stays_filtered_but_links_to_newer_evidence(self):
        import local_embed
        a = self.mark('A/1')
        self.mark('B/1','update',[a])
        def vectors(texts,**kwargs):
            return [[1.0]+[0.0]*1023 for _ in texts]
        with patch.object(local_embed,'model_id',return_value='a'*64), \
             patch.object(local_embed,'embed',side_effect=vectors):
            self.call('index','message','A')
            out = self.call('search','例会','--kind','message','--sid','A',
                            '--hybrid','--check','--context','after')
        self.assertIn('~A/M01',out)
        self.assertIn('旧版 '+a,out)
        self.assertNotIn('西楼',out)
        self.assertIn('西楼',self.call('resolve','--id',a))
        self.assertLessEqual(len(out.encode())+1,300)

    def test_future_effective_and_unmarked_sources(self):
        a = self.mark('A/1')
        self.mark('B/1','update',[a],effective='2099-01-01')
        self.assertIn('北楼',self.current('--at','2025-01-01'))
        self.assertIn('西楼',self.current('--at','2099-01-01'))
        self.assertIn('未标注',self.call('search','小花园','--kind','message','--check'))
        self.assertNotIn('未标注',self.call('search','小花园','--kind','message'))
        with self.assertRaises(ValueError):
            self.call('search','小花园','--check')
