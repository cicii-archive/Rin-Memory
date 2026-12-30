import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlparse

def _probe():
    import sqlite3
    from tests.engine.test_recovery import Lane
    from rin2.engine import Engine
    from rin2.store import Message

    lane = Lane()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        external = root / "unsubmitted"
        home = root / "engine"
        external.mkdir()
        home.mkdir()

        project = external / "project.md"
        session = external / "session.jsonl"
        fake_db = external / "fake.sqlite3"

        project.write_text("# synthetic project\n未提交 OUT77\n", encoding="utf-8")
        session.write_text(
            json.dumps({"role": "user", "text": "未提交 OUT77"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        fake_db.write_bytes(b"SQLite format 3\x00SYNTHETIC-OUT77")

        hits = []
        armed = True

        def audit(event, args):
            if not armed or event not in {"open", "os.listdir", "os.scandir", "sqlite3.connect"}:
                return
            name = args[0]
            if not isinstance(name, (str, bytes, Path)):
                return
            name = os.fsdecode(name)
            if name.lower().startswith("file:"):
                name = unquote(urlparse(name).path)
                if os.name == "nt" and name.startswith("/"):
                    name = name[1:]
            if Path(os.path.abspath(name)).is_relative_to(external):
                hits.append(event)
                raise PermissionError("unsubmitted file")

        with session.open("a", encoding="utf8") as write_handle:
            sys.addaudithook(audit)
            try:
                for control in (lambda: project.read_text("utf8"),
                                lambda: sqlite3.connect(fake_db.as_uri()+"?mode=ro", uri=True),
                                lambda: os.listdir(external)):
                    try:
                        control()
                    except PermissionError:
                        pass
                    else:
                        raise AssertionError("audit control failed")
                assert len(hits) == 3
                hits.clear()

                with closing(Engine(home, remote=lane, auto_index=False)) as e:
                    e.s.configure("A", record=True, recall=True, remote=True)
                    e.append("A", "src", [Message(1, "t", "user", "OPEN42 已取消。", external=True)])
                    e.finish("A", "src")

                    for bad in (
                        {"path": str(project)},
                        {"sid": "synthetic-sid"},
                        str(session),
                    ):
                        try:
                            e.append("A", "dummy", [bad])
                        except ValueError:
                            pass
                        else:
                            raise AssertionError(f"expected ValueError for {bad!r}")

                    assert e.s.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1

                with closing(Engine(home, remote=lane)) as e:
                    assert e.workers.wait(4) and not e.workers.errors
                    assert lane.graph == ["OPEN42 已取消。"], lane.graph
                    result = e.prompt("A", "r", "t1", "OPEN42", strategy="literal")
                    assert result["items"][0]["text"] == "OPEN42 已取消。"

                    write_handle.write(
                        json.dumps({"role": "user", "text": "未提交 OUT77"}, ensure_ascii=False) + "\n"
                    )
                    write_handle.flush()
                    time.sleep(0.15)

                    assert e.s.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
                    assert not e.s.lexical("A", "OUT77")
                assert not hits, hits
            finally:
                armed = False


class TestInputBoundary(unittest.TestCase):
    def test_subprocess_probe(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "tests.engine.test_input_boundary", "--probe"],
            timeout=30,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    if "--probe" in sys.argv:
        _probe()
    else:
        unittest.main()
