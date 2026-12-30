"""Writer isolation and reference equivalence for the optional vector acceleration."""
from array import array
from concurrent.futures import ThreadPoolExecutor
import random
import tempfile
import threading
import unittest
from unittest.mock import patch

from rin2.store import Message, Store
from rin2.vectors import VectorIndex, _accelerated, _plain, _scan, _unit
from tests.engine.test_indexes import FakeVectors


class ScanCases(unittest.TestCase):
    def test_changing_scope_during_scan_denies_whole_batch_without_blocking_writer(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root)
            try:
                for project in ("A","B"):
                    store.configure(project,record=True,recall=True,embedding=True)
                store.share("A","B",True)
                mid=store.append("A","writes",Message(1,"u1","user","书已寄出"))
                idx=VectorIndex(store,FakeVectors())
                self.assertEqual(idx.fill(),1)
                self.assertIn(mid,idx.search("B","阅读"))
                started,finish=threading.Event(),threading.Event()
                def delayed(*args):
                    started.set()
                    if not finish.wait(5):
                        raise TimeoutError("reader stayed locked")
                    yield from _scan(*args)
                with patch("rin2.vectors._scan",delayed), ThreadPoolExecutor(max_workers=2) as pool:
                    result=pool.submit(idx.search,"B","阅读")
                    try:
                        self.assertTrue(started.wait(2))
                        writer=pool.submit(store.append,"A","writes",Message(2,"u2","user","书又退回了"))
                        self.assertTrue(writer.result(2))
                        pool.submit(store.share,"A","B",False).result(2)
                    finally:
                        finish.set()
                    self.assertFalse(result.result(2))
                self.assertFalse(idx.search("B","阅读"))
                self.assertIn(mid,idx.search("A","阅读"))
            finally:
                store.close()

    def test_ranks_across_uneven_blocks_and_invalid_rows(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("optional NumPy unavailable")
        rng=random.Random(505)
        q=_unit([1,0,0])
        vectors=[_unit([rng.random(),rng.random(),rng.random()]) for _ in range(1037)]
        vectors.extend([array("f",[float("inf"),0,1]),array("f",[0,1]),
                        array("f",[0,float("nan"),1]),q])
        rows=[(str(i),v.tobytes(),i%2) for i,v in enumerate(vectors)]
        expected=list(_plain(rows,q,.56))
        actual=list(_accelerated(rows,q,.56,np))
        self.assertEqual([r[1:] for r in actual],[r[1:] for r in expected])
        self.assertAlmostEqual(actual[-1][0],1)
        for left,right in zip(actual,expected):
            self.assertAlmostEqual(left[0],right[0],12)
