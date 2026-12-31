"""Opt-in paired rerun using only the bundled synthetic messages."""
import argparse
from contextlib import closing
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from rin2.deepseek import DeepSeek, HOST, MODEL, _BUILD, _STEP
from rin2.delivery import render
from rin2.follow import LPlus
from rin2.graph import GraphIndex
from rin2.ollama import Ollama
from rin2.store import Message

from ..scoring.score import ARMS, IDS, ROOT, check, read, require, summarize
from .variant import SpanGraph, PROMPT, DIRECT, NEW, Wider


class Reader(DeepSeek):
    def __init__(self, arm, replay=None):
        super().__init__()
        self.instruction = {"B": PROMPT, "C": DIRECT, "D": DIRECT}.get(arm, _STEP)
        self.replay = replay
        self.steps = []

    def step(self, question, records, *, timeout):
        payload = {"question": question, "records": records}
        if self.replay is not None and not self.steps:
            original, response, tokens = self.replay
            require(original == payload, "first-hop inputs differ")
        else:
            response = self._complete("step", self.instruction, payload, timeout)
            tokens = list(self.usage[-1][1:])
        self.steps.append((payload, response, tokens))
        return response


def install(engine, history):
    engine.s.configure("A", record=True, recall=True, remote=True, embedding=True)
    ids = []
    for r in history:
        message = Message(r["pos"], r["turn"], r["phase"], r["text"], r["stamp"], True)
        ids.extend(engine.append("A", r["sid"], [message]))
    for sid in dict.fromkeys(r["sid"] for r in history):
        engine.finish("A", sid)
    require(len(ids) == len(history), "message not admitted")
    return ids


def run_arm(case, arm, model, cache, builder, replay=None):
    # The label and expected spans never enter the builder or reader.
    reader = Reader(arm, replay)
    with TemporaryDirectory() as home, closing(LPlus(
        home, automatic=True, auto_index=False, remote=reader, embedder=model, sync_seconds=30
    )) as e:
        ids = install(e, case["history"])
        while section := e.graph.prepare():
            records = section.records()
            key = json.dumps(records, sort_keys=True)
            if key not in cache:
                instruction = NEW if arm == "new" else _BUILD
                cache[key] = builder._complete("graph", instruction, records, 120)
            require(e.graph.commit(section, cache[key]), "graph commit failed")
        while e.vectors.fill():
            pass
        n, cues, indexed = e.s.db.execute(
            "SELECT (SELECT count(*) FROM vectors), (SELECT count(*) FROM cues), "
            "(SELECT count(*) FROM cue_vectors)"
        ).fetchone()
        require((n, indexed) == (len(ids), cues), "incomplete index")

        graph = {"B": SpanGraph, "C": SpanGraph, "D": Wider}.get(arm, GraphIndex)
        e.graph = graph(e.s, reader)
        hops = []

        def audit(offered, selected, more, **_):
            _, response, tokens = reader.steps[-1]
            view = None
            if response.get("inspect_span"):
                request, = response["inspect_span"]
                anchor = offered[int(request["anchor"][1:])]
                view = [ids.index(anchor), request["before"], request["after"]]
            hops.append(dict(offered=list(map(ids.index, offered)),
                             selected=list(map(ids.index, selected)),
                             expand=list(map(ids.index, more)), view=view, tokens=tokens))

        e.graph.audit = audit

        def collect(batch):
            size = len(render(batch).encode("utf-8"))
            require(size <= e.budget.bytes, "batch budget")
            spans = []
            for item in batch["items"]:
                i = ids.index(item["id"])
                lo, hi = item["span"]
                require(item["text"] == case["history"][i]["text"][lo:hi], "text mismatch")
                spans.append([i, lo, hi])
            if batch["batch"]:
                require(e.delivery.acknowledge("A", arm, batch["batch"], "delivered"), "ack")
            return spans, size

        first, n = collect(e.prompt("A", arm, "request", case["question"], allow_remote=True,
                                    strategy="mixed", approved_epoch=e.s.policy("A")["epoch"]))
        while e.busy():
            time.sleep(0.01)
        ctx = e.queries[arm]
        require(ctx["remote"] and not ctx["pending"] and not ctx["semantic_failed"], "retrieval")
        late, m = collect(e.tool("A", arm))
        ticket, status, _ = e.runs.get(arm, (None, "no_roots", None))
        require(status in ("done", "budget", "no_roots") and len(hops) == len(reader.steps),
                f"reader failed: {status}")
        roots = list(map(ids.index, ticket.roots)) if ticket else []
        row = dict(roots=roots, first=first, hops=hops, late=late, bytes=n + m)
        check(case, row)
        return row, reader.steps


def experiment(names, out, model):
    out.mkdir(exist_ok=False)
    caches = {k: {} for k in ("span", "old", "new")}
    builders = {k: DeepSeek() for k in caches}
    for i, name in enumerate(names):
        case = read(ROOT / "cases", name)
        rows = {}
        order = ("A", "B", "C", "D", "old", "new") if i % 2 == 0 else (
            "B", "A", "C", "D", "new", "old")
        for arm in order:
            group = arm if arm in ("old", "new") else "span"
            replay = None
            if arm == "D":
                # Only the first hop can differ in width. Do not resample C's decision.
                if not c_steps or not c_steps[0][1].get("inspect_span"):
                    rows["D"] = rows["C"]
                    continue
                replay = c_steps[0]
            rows[arm], steps = run_arm(case, arm, model, caches[group], builders[group], replay)
            if arm == "C":
                c_steps = steps
            if arm in "ABCD":
                baseline = rows[order[0]]
                require(all(baseline[k] == rows[arm][k] for k in ("first", "roots")),
                        "different starting points")
        ordered = {k: rows[k] for k in ARMS}
        with (out / (name + ".json")).open("x", encoding="utf-8") as f:
            json.dump(ordered, f, ensure_ascii=False, indent=2)
        print(name, {k: check(case, v) for k, v in ordered.items()}, flush=True)
    for k, builder in builders.items():
        print(k, "builds", len(builder.usage), "build tokens", sum(a+b for _, a, b in builder.usage))
    if len(names) == len(IDS):
        summarize(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True,
                        help="allow paid DeepSeek requests on synthetic cases")
    parser.add_argument("--port", type=int, default=11434, help="local Ollama port")
    parser.add_argument("--out", type=Path, required=True, help="new directory")
    parser.add_argument("--case", choices=IDS)
    args = parser.parse_args()
    require((HOST, MODEL) == ("api.deepseek.com", "deepseek-flash"), "unexpected endpoint/model")
    model = Ollama(args.port)
    print("bge-m3", model.identity())
    experiment([args.case] if args.case else IDS, args.out, model)


if __name__ == "__main__":
    main()
