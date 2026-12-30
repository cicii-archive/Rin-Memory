"""Synthetic reading, budget and privacy checks. No production archives."""
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive
import rawlog
import reader
import rin
from snippets import adjacent_excerpt, excerpt, neighbor_offsets


class SnippetTests(unittest.TestCase):
    def test_preserve_dates_and_newlines(self):
        s = '7月18日周六早上从北门出发\n到湖边看日出'
        self.assertEqual(excerpt(s,'湖边',200),s.replace('\n',' '))
        self.assertIn('“白桦”',adjacent_excerpt('讨论拖了很长时间，最终决定用“白桦”，明天开始。',39))

    def test_random_utf8_hit_and_markers(self):
        rng = random.Random(1201)
        for budget in range(0,220):
            for q in ('月🌙','ABC','花园'*24):
                a = ''.join(rng.choices('蛙😊AB。',k=rng.randrange(0,120)))
                b = ''.join(rng.choices('林🌱。x',k=rng.randrange(0,120)))
                result = excerpt(a+q+b,q,budget)
                self.assertLessEqual(reader.size(result),budget)
                self.assertNotIn('�',result)
                if budget>=reader.size(q)+6:
                    self.assertIn(q,result)
                    if not result.startswith('…'):
                        self.assertTrue((a+q+b).startswith(result.rstrip('…')))
                    if not result.endswith('…'):
                        self.assertTrue((a+q+b).endswith(result.lstrip('…')))

    def test_conservative_directions(self):
        for text in ('A是梨，B是橘子。','准备好了？','请确认。'):
            self.assertEqual(neighbor_offsets(text,'auto'),(1,))
        for text in ('B吧。','对，就这样。','就第二个','好的'):
            self.assertEqual(neighbor_offsets(text,'auto'),(-1,))
        for text in ('今天真是好天气','好天气','之前问过吗？已经解决了。','不是所有苹果都红。'):
            self.assertFalse(neighbor_offsets(text,'auto'))


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.dbpath = self.home/'rin.sqlite'
        self.cli = rin.cli()
        with archive.connect(self.home,True) as db:
            for sid in ['A','B']:
                db.execute('INSERT INTO sessions VALUES(?,?,?,NULL,NULL,8)',(sid,sid,'2026-01-01'))
            db.executemany('INSERT INTO messages VALUES(?,?,?,?,?)',[
                ('A',1,'甲','周末选蓝船还是红船？',None),
                ('A',2,'乙','就第二个。',None),
                ('A',3,'甲','船已订。',None),
                ('A',4,'乙','船票在这里。','2026-01-02'),
                ('A',6,'甲','间隔后的消息',None),
                ('A',7,'乙','🌱'*50+'树林'+'x'*500,None),
                ('B',1,'甲','另一会话',None)])

    def run_cli(self,*args):
        return rin.run(self.cli.parse_args(['--home',str(self.home),*args]))

    def search(self,*args):
        return self.run_cli('search',*args,'--kind','message')

    def test_context_is_optional_scoped_and_deduped(self):
        before = self.dbpath.read_bytes()
        self.assertNotIn('第二个',self.search('蓝船'))
        self.assertIn('+A/M02 乙 就第二个',self.search('蓝船','--context'))
        self.assertIn('+A/M01 甲',self.search('第二个','--context','auto'))
        out = self.search('船','--context','both')
        self.assertEqual(out.count('第二个'),1)
        self.assertEqual(out.count('船已订'),1)
        self.assertNotIn('另一会话',out)
        self.assertNotIn('间隔',out)
        self.assertEqual(before,self.dbpath.read_bytes())

    def test_seen_only_affects_this_search(self):
        self.assertNotIn('第二个',self.search('蓝船','--context','--seen','A/M02'))
        self.assertEqual(self.search('蓝船','--seen','A/M01'),reader.EMPTY)
        self.assertIn('蓝船',self.run_cli('read','A','1'))
        self.assertIn('蓝船',self.search('蓝船'))
        with self.assertRaises(ValueError):
            self.search('蓝船','--seen','A/nope')
        with self.assertRaises(ValueError):
            self.run_cli('search','船','--kind','note','--context')

    def test_do_not_bypass_date_or_missing_message(self):
        self.assertNotIn('船票',self.search('已订','--date','2026-01-01','--context','after'))
        self.assertNotIn('船票',self.search('间隔','--context','before'))
        self.assertNotIn('间隔',self.search('船票','--context','after'))

    def test_offset_counts_hits_and_never_exceeds_cap(self):
        for offset,n in enumerate([1,3,4]):
            text = self.search('船','--context','both','--offset',str(offset),
                               '--budget','192','--limit','1')
            self.assertLessEqual(reader.size(text)+1,192)
            self.assertTrue(text.startswith(f'A/M0{n} '))
            if offset<2:
                self.assertTrue(text.endswith(f'续 --offset {offset+1}'))
            else:
                self.assertNotIn('续 --offset',text)

    def test_meter_counts_output_stops_and_does_not_block_reread(self):
        spent = 0
        for args in [('search','蓝船','--kind','message','--context'),('read','A','7')]:
            out = self.run_cli('--meter',f'{spent}/450',*args)
            spent += reader.size(out)+1
            self.assertTrue(out.endswith(f'[{spent:03}/450]'))
            self.assertLessEqual(spent,450)
        self.assertIn('原文片段',out)
        with patch('archive.connect',side_effect=AssertionError('unexpected read')):
            with self.assertRaisesRegex(ValueError,'停止查询'):
                self.run_cli('--meter',f'{spent}/450','search','船')
        self.assertIn('树林',self.run_cli('read','A','7'))

    def test_meter_guards_writes_and_bounds(self):
        for value in ('0/999','0/192','0/100000000000'):
            out = self.run_cli('--meter',value,'--cap','192','search','树林','--kind','message')
            self.assertIn('树林',out)
            self.assertLessEqual(reader.size(out)+1,192)
        for value in ('-1/500','bad','90/20','1/2/3'):
            with self.assertRaises(ValueError):
                self.run_cli('--meter',value,'search','船')
        with self.assertRaises(ValueError):
            self.run_cli('--meter','0/400','note','x','y','--body','z','--pending')

    def test_raw_neighbors_never_expose_suppressed_body(self):
        with archive.connect(self.home,True,existing=True) as db:
            rawlog.tables(db)
            sid = rawlog.thread(db,'Work','tmp')['sid']
            rawlog.append(db,sid,[rawlog.Line(str(i),str(i),None,'Rin','work',text)
                                  for i,text in enumerate(('选择哪种布？','就第二个。','隐私示例','绿布'),1)])
            # An inconsistent legacy row must still be hidden.
            db.execute("UPDATE raw_lines SET body='遮挡内容' WHERE n=3")
        result = self.run_cli('--meter','0/800','raw','search','布','--context','both')
        self.assertIn(f'+{sid}/M02',result)
        self.assertNotIn('遮挡',result)
        self.assertEqual(self.run_cli('raw','search','遮挡'),reader.EMPTY)
        self.assertNotIn('就第二个',self.run_cli('raw','search','布','--context','both',
                                                '--seen',sid+'/M02'))
        self.assertLessEqual(reader.size(result)+1,300)
