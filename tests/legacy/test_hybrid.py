"""Synthetic archives only. No running model required."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive
import hybrid
import local_embed
import rawlog
import rin


def axis(n):
    v = [0.0]*1024
    v[n] = 1.
    return v


class OllamaTests(unittest.TestCase):
    def test_loopback_only_and_normalize(self):
        with patch('http.client.HTTPConnection') as http:
            conn = http.return_value
            resp = conn.getresponse.return_value
            resp.status = 200
            resp.read.return_value = json.dumps(dict(embeddings=[[3,4]+[0]*1022])).encode()
            self.assertEqual(local_embed.embed(['青'])[0][:2],[.6,.8])
            self.assertEqual(http.call_args.args,('127.0.0.1',11434))
            method,path,data,_ = conn.request.call_args.args
            self.assertEqual((method,path),('POST','/api/embed'))
            self.assertEqual(json.loads(data)['input'],['青'])
            conn.close.assert_called_once()
            resp.read.return_value = json.dumps(dict(models=[
                dict(name='bge-m3:latest',digest='a'*64)])).encode()
            self.assertEqual(local_embed.model_id(),'a'*64)

    def test_reject_bad_responses_without_echo(self):
        with patch('http.client.HTTPConnection') as http:
            conn = http.return_value
            resp = conn.getresponse.return_value
            for bad in ([],[1.]*1023,[0]*1024,[True]*1024,[float('inf')]*1024,
                        [float('nan')]*1024,['sensitive']*1024):
                resp.status = 200
                resp.read.return_value = json.dumps(dict(embeddings=[bad])).encode()
                with self.assertRaises(local_embed.Unavailable) as error:
                    local_embed.embed(['sensitive'])
                self.assertNotIn('sensitive',str(error.exception))
            resp.status = 302
            with self.assertRaises(local_embed.Unavailable):
                local_embed.embed(['x'])
            self.assertEqual(conn.close.call_count,8)


class HybridTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cli = rin.cli()
        with archive.connect(self.root,True) as db:
            for sid in ('A','B'):
                db.execute("INSERT INTO sessions(sid,dt) VALUES(?,'2026-01-01')",(sid,))
            db.executemany('INSERT INTO messages VALUES(?,?,?,?,?)',[
                ('A',1,'甲','门前有松鼠',None),('A',2,'乙','树上有小动物',None),
                ('A',3,'甲','红松鼠','2026-01-02'),('A',4,'甲','无关',None),
                ('B',1,'甲','果园小动物',None)])
        model = patch('local_embed.model_id',return_value='a'*64)
        self.model = model.start()
        self.addCleanup(model.stop)
        embed = patch('local_embed.embed',side_effect=lambda texts,**kw:
                      [axis(int(t=='无关')) for t in texts])
        self.embed = embed.start()
        self.addCleanup(embed.stop)

    def call(self,*args):
        return rin.run(self.cli.parse_args(['--home',str(self.root),*args]))

    def search(self,q,*opts):
        return self.call('search',q,'--kind','message','--hybrid',*opts)

    def test_explicit_incremental_and_offline(self):
        self.assertIn('无索引',self.search('松鼠'))
        self.model.assert_not_called()
        self.assertIn('写入 4',self.call('index','message','A'))
        self.assertIn('复用 4',self.call('index','message','A'))
        self.call('search','松鼠','--kind','message')
        self.search('松鼠','--mid','1')
        self.embed.assert_called_once()
        self.model.return_value = 'b'*64
        self.assertIn('版本不符',self.search('门前'))
        self.model.side_effect = local_embed.Unavailable
        result = self.search('门前')
        self.assertIn('模型不可用',result)
        self.assertIn('门前',result)
        self.assertNotIn('小动物',result)
        with self.assertRaises(ValueError):
            self.call('index','message','A')

    def test_rank_filter_context_and_budget(self):
        for s in ('A','B'):
            self.call('index','message',s)
        out = self.search('松鼠','--sid','A')
        self.assertEqual(out.splitlines(),['A / M01 门前有松鼠','A / M03 红松鼠'])
        self.assertEqual(self.embed.call_count,2)
        out = self.search('门前','--sid','A','--limit','1')
        self.assertIn('续 --offset 1',out)
        out = self.search('门前','--sid','A','--offset','1','--limit','1')
        self.assertTrue(out.startswith('~A / M02'))
        out = self.search('松鼠','--date','2026-01-01','--seen','A/M02','--context','both')
        self.assertIn('~B/M01',out)
        self.assertNotIn('A/M02',out)
        self.assertNotIn('A/M03',out)
        self.assertNotIn('无关',out)
        out = self.call('--meter','0/192','search','生物','--hybrid','--kind','message')
        self.assertLessEqual(len(out.encode())+1,192)
        self.assertTrue(out.endswith(f'[{len(out.encode())+1:03d}/192]'))

    def test_intent_separate_from_literal_and_one_suggestion(self):
        self.call('index','message','A')
        out = self.search('门前','--intent','门口看到了什么动物')
        self.embed.assert_called_with(['门口看到了什么动物'])
        self.assertTrue(out.startswith('A / M01'))
        self.assertIn('~A / M02',out)
        self.assertNotIn('红松鼠',out)
        self.assertEqual(len(self.search('果子').splitlines()),1)
        self.assertTrue(self.search('果子','--seen','A/M01').startswith('~A / M02'))
        with self.assertRaises(ValueError):
            self.call('search','松鼠','--intent','动物')
        with self.assertRaises(ValueError):
            self.search('松鼠','--intent','  ')

    def test_version_change_and_failed_batch_leave_no_index(self):
        self.model.side_effect = ['a'*64,'b'*64]
        with self.assertRaises(ValueError):
            self.call('index','message','A')
        with archive.connect(self.root) as db:
            self.assertFalse(hybrid.exists(db,'m3_messages'))
        self.model.side_effect = None
        self.embed.side_effect = local_embed.Unavailable
        with self.assertRaises(ValueError):
            self.call('index','message','A')
        self.assertIn('无索引',self.search('松鼠'))

    def test_raw_suppression_and_forget(self):
        with archive.connect(self.root,True,existing=True) as db:
            rawlog.tables(db)
            sid = rawlog.thread(db,'Work','synthetic')['sid']
            rawlog.append(db,sid,[rawlog.Line(str(i),str(i),None,'Rin','work',text)
                                  for i,text in enumerate(['栗树','隐私示例','橡树'],1)])
            db.execute("UPDATE raw_lines SET body='隐藏' WHERE n=2")
        self.assertIn('写入 2',self.call('index','raw',sid))
        self.assertEqual(self.embed.call_args.args[0],['栗树','橡树'])
        self.call('raw','forget',sid,'1','--confirm')
        out = self.call('raw','search','树林','--hybrid','--context','both')
        self.assertIn('橡树',out)
        self.assertNotIn('栗树',out)
        self.assertNotIn('隐藏',out)
        with archive.connect(self.root) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT n FROM m3_raw')],[3])

    def test_inflight_edit_and_delete(self):
        def race(texts,**kw):
            with archive.connect(self.root,True,existing=True) as db:
                db.execute("UPDATE messages SET body='更新' WHERE sid='A' AND n=2")
            return [axis(0) for _ in texts]
        self.embed.side_effect = race
        self.assertIn('跳过 1',self.call('index','message','A'))
        with archive.connect(self.root,True,existing=True) as db:
            db.execute("UPDATE messages SET body='修订' WHERE n=1")
            self.assertEqual([r[0] for r in db.execute('SELECT n FROM m3_messages ORDER BY n')],[3,4])
            db.execute("DELETE FROM sessions WHERE sid='A'")
            self.assertEqual(db.execute('SELECT count(*) FROM m3_messages').fetchone()[0],0)

    def test_no_sensitive_or_long_input_and_no_invented_result(self):
        with archive.connect(self.root,True,existing=True) as db:
            db.executemany("INSERT INTO messages VALUES('A',?,'甲',?,NULL)",
                           [(5,'隐私示例'),(6,'字'*4097),(7,'别保存')])
        self.assertIn('跳过 3',self.call('index','message','A'))
        self.assertEqual(len(self.embed.call_args.args[0]),4)
        self.assertIn('查询未编码',self.search('隐私'))
        self.embed.assert_called_once()
        self.embed.side_effect = lambda texts: [axis(2)]
        self.assertEqual(self.search('从未提过'),'未找到记录')
