"""Offline demo. Both projects and all messages are synthetic."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from contextlib import closing
from tempfile import TemporaryDirectory
from rin2.engine import Engine
from rin2.store import Message

with TemporaryDirectory() as home:
    with closing(Engine(home)) as engine:
        engine.s.configure("A", record=True, recall=True)
        engine.s.configure("B", recall=True)
        ids = engine.append("A", "author", [
            Message(1, "t1", "user", "PINE51 交付 PDF 和 CSV。", "2026-03-01T10:00:00+08:00"),
            Message(2, "t2", "user", "更正，取消 CSV，保留原件。", "2026-03-01T10:01:00+08:00"),
            Message(3, "t2", "final", "只完成 PDF 草稿，尚未验收。", "2026-03-01T10:02:00+08:00"),
        ])
        engine.finish("A", "author")

    with closing(Engine(home)) as engine:
        question = "PINE51 最新要求是什么？"
        first = engine.prompt("A", "reader", "turn1", question)
        assert [p["id"] for p in first["items"]] == ids
        assert not engine.wait("A", "reader")["items"]
        assert not engine.prompt("B", "blocked", "turn1", question)["items"]
        engine.s.share("A", "B", True)
        shared = engine.prompt("B", "shared", "turn1", question)
        assert [p["id"] for p in shared["items"]] == ids
        engine.s.share("A", "B", False)
        assert not engine.compact("B", "shared")["items"]
        for part in first["items"]:
            print(part["position"], part["speaker"], part["text"])
