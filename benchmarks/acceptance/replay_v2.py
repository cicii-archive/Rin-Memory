"""Current-engine V2 lexical baseline. No model or remote client."""
from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from background import background
from verify import load

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from rin2.delivery import Budget
from rin2.engine import Engine
from rin2.store import Message


def run(name, bank):
    with TemporaryDirectory() as home, closing(
        Engine(home, auto_index=False, budget=Budget(bytes=2400))
    ) as engine:
        engine.s.configure("A", record=True, recall=True)
        sessions = {}
        for alias, msg in bank["sources"].items():
            sessions.setdefault(msg["session"], []).append((alias, msg["role"], msg["text"]))
        aliases = {}
        for day, (sid, messages) in enumerate(sessions.items(), 1):
            items = []
            for pos, (_, role, text) in enumerate(messages, 1):
                stamp = (f"2026-05-{day:02d}T12:{pos:02d}:00+08:00" if name == "main"
                         else "2026-04-03T00:00:00Z")
                turn = ("t1" if pos <= 3 else "t2") if name == "main" else "u"
                items.append(Message(pos, turn, role, text, stamp))
            ids = engine.append("A", sid, items)
            if name == "main":
                engine.finish("A", sid)
            for mid, (alias, _, _) in zip(ids, messages, strict=True):
                aliases[mid] = alias
        for i, text in enumerate(background(bank["background"])):
            alias = f"BG{i}"
            stamp = "2025-03-10T01:00:00Z" if name == "main" else "2026-04-03T00:00:00Z"
            mid, = engine.append("A", alias, [Message(1, "t1" if name == "main" else "u", "user", text, stamp)])
            aliases[mid] = alias
        if len(aliases) != 1000:
            raise ValueError("incomplete corpus")
        print(name, "sources", len(aliases))
        complete = silent = intrusions = 0
        for c in bank["cases"]:
            batch = engine.prompt("A", "reader-" + c["id"], "once", c["question"],
                                  strategy="literal", allow_remote=False)
            actual = [aliases[m["id"]] for m in batch["items"]]
            if c["required"]:
                complete += set(c["required"]) <= set(actual)
            else:
                silent += not actual
            intrusions += bool(set(actual) - set(c["allowed"]))
            print(c["id"], "current", actual, "historical", c["results"]["literal"]["first"])
        print(name, "complete", complete, "silent", silent, "with unrelated", intrusions)


if __name__ == "__main__":
    for label, dataset in load("v2").items():
        run(label, dataset)
