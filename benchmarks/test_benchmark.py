"""No network, no desktop credentials, no permanent database."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .experiments import run
from .scoring import score


class Vectors:
    def identity(self, timeout=2):
        return "a" * 64

    def embed(self, texts, timeout=30):
        return [[1.0, 0.0] if "浮桥节" in text else [0.0, 1.0] for text in texts]


def respond(self, method, path, payload, timeout):
    system, user = payload["messages"]
    data = json.loads(user["content"])
    if isinstance(data, list):
        if not data or any("needed" in r or "question" in r for r in data):
            raise ValueError("expected history only")
        answer = {"events": []}
    else:
        answer = {"select": ["m0"], "expand": []}
        if system["content"] == run.DIRECT and not self.steps:
            answer["inspect_span"] = [{"anchor": "m0", "before": 0, "after": 1}]
    return {"usage": {"prompt_tokens": 3, "completion_tokens": 1},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}


class Benchmark(unittest.TestCase):
    def test_evidence(self):
        self.assertIsNone(score.covers([], []))
        self.assertFalse(score.covers([[0, 913, 954]], [[0, 0, 900]]))
        self.assertFalse(score.covers([[0, 0, 4], [1, 0, 5]], [[0, 0, 4]]))
        self.assertTrue(score.covers([[0, 1, 4]], [[0, 0, 4]]))

    def test_saved_runs(self):
        with redirect_stdout(StringIO()):
            score.summarize(score.ROOT / "results")
        totals = []
        for arm in score.ARMS:
            totals.append(sum(score.check(score.read(score.ROOT / "cases", name),
                                          score.read(score.ROOT / "results", name)[arm])
                              for name in score.DISTANT))
        self.assertEqual(totals, [0, 0, 1, 6, 0, 4])

    @patch.object(run.DeepSeek, "_request", respond)
    def test_pipeline(self):
        with TemporaryDirectory() as home, redirect_stdout(StringIO()):
            out = Path(home) / "test"
            run.experiment(["D1"], out, Vectors())
            result = score.read(out, "D1")
            self.assertEqual(result["C"]["hops"][0], result["D"]["hops"][0])
            self.assertIn(5, result["D"]["hops"][1]["offered"])
            self.assertNotIn(5, result["C"]["hops"][1]["offered"])
            with self.assertRaises(FileExistsError):
                run.experiment(["D1"], out, Vectors())
