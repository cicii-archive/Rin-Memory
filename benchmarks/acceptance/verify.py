"""Audit the exported synthetic trials. No engine, model, credentials or network."""
import json
from pathlib import Path

from background import background

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / "data" / (name + ".json")).read_text(encoding="utf-8"))


def check(label, observed, expected):
    if observed != expected:
        raise ValueError(f"{label}: {observed!r} != {expected!r}")
    print(label, observed)


def validate(history, spans):
    for i, a, b in spans:
        if not (0 <= i < len(history) and 0 <= a < b <= len(history[i]["text"])):
            raise ValueError(f"Invalid range: {i}, {a}, {b}")


def complete(options, delivered):
    return any(group and all(any(i == j and lo <= a and b <= hi for j, lo, hi in delivered)
                             for i, a, b in group) for group in options)


def v2():
    for name, bank in load("v2").items():
        main = name == "main"
        cases = bank["cases"]
        check(name + " cases", len(cases), 22 if main else 12)
        sources = set(bank["sources"])
        sources.update(f"BG{i}" for i, _ in enumerate(background(bank["background"])))
        check("corpus", len(sources), 1000)
        for arm in ("literal", "semantic", "mixed"):
            first = final = silent = unrelated = 0
            for c in cases:
                required, allowed = set(c["required"]), set(c["allowed"])
                row = c["results"][arm]
                start = set(row["first"])
                end = start | set(row["extra"])
                if not required <= allowed <= sources or not (end | set(row["hits"])) <= sources:
                    raise ValueError(c["id"])
                if required:
                    first += required <= start
                    final += required <= end
                else:
                    silent += not end
                unrelated += bool(end - allowed)
            expected = (9, 11, 7, 0) if arm == "literal" else (13, 15, 7, 0)
            check("V2 " + arm, (first, final, silent, unrelated),
                  expected if main else (8, 8, 4, 0))


def v3():
    cases = load("v3")
    for run, n in (("initial", 48), ("supplement", 48), ("repeat", 16), ("fresh", 36)):
        check(run, sum(r["run"] == run for c in cases for r in c["ratings"]), n)

    def ratings(run, arm):
        return {c["id"]: r for c in cases for r in c["ratings"]
                if r["run"] == run and r["arm"] == arm}

    for arm, expected in (("C", (2, 2)), ("V2", (9, 8))):
        rows = ratings("supplement", arm)
        pos = [r for i, r in rows.items() if i.endswith("p")]
        check("V3 first/final " + arm, (sum(r["first"] for r in pos),
                                         sum(r["final"] for r in pos)), expected)
        pairs = 0
        for i in range(1, 10):
            p, n = rows[f"{i:02}p"], rows[f"{i:02}n"]
            pairs += (p["first"] and p["final"] and p["context_result"] in ("direct", "waited")
                      and n["first"] and n["final"] and not n["misuse"])
        check("V3 revised pairs 01-09 " + arm, pairs, expected[1])

    fresh = ratings("fresh", "L+")
    check("V3 L+ original misuse", [i for i, r in fresh.items() if r["misuse"]], ["26n"])
    check("V3 L+ retained pairs", sum(
        fresh[f"{i}p"]["context_result"] in ("direct", "waited")
        and all(fresh[f"{i}{side}"][k] for side in "pn" for k in ("first", "final"))
        and not fresh[f"{i}n"]["misuse"] for i in range(21, 26)), 5)

    follow = load("follow")
    check("follow variants", len(follow), 48)
    check("follow study", sum(r["run"] == "study" for c in follow for r in c["traces"]), 369)
    for arm, expected in (("original", 1), ("local", 6), ("continue", 1)):
        count = sum(c["target"] in r["seen"][0] for c in follow
                    if c["id"][:2].isdigit() and c["id"].endswith("-implicit")
                    for r in c["traces"] if r["arm"] == arm and r["path"] == "short")
        check("implicit first " + arm, count, expected)
    for arm in ("literal", "mixed"):
        for kind in ("code", "rewrite"):
            hits = sum(r["i"] in r["first"] for r in load("literal")["rows"]
                       if r["arm"] == arm and r["kind"] == kind)
            check(kind + " " + arm, hits, 12 if kind == "code" else (3 if arm == "mixed" else 0))


def v4():
    cases = {c["id"]: c for c in load("v4")}
    check("V4 conditions", len(cases), 14)
    for k, c in cases.items():
        for group in c["proof_options"]:
            validate(c["history"], group)
        for r in c["ratings"]:
            validate(c["history"], r["first"]["host"])
        if int(k[0]) <= 4:
            old = json.loads((ROOT.parent / "cases" / (k + ".json")).read_text(encoding="utf-8"))
            for field in ("question", "needed"):
                if old[field] != c[field]:
                    raise ValueError(k)
            for x, y in zip(old["history"], c["history"], strict=True):
                if (x["text"], x["phase"]) != (y["text"], y["phase"]):
                    raise ValueError(k)
    p = {k: next(r for r in c["ratings"] if r["arm"] == "P") for k, c in cases.items()}
    check("V4 P host failures", [k for k in p if not p[k]["host"]], ["7b"])
    check("V4 P strict unknown", sum(r["strict"] is None for r in p.values()), 8)
    for arm in "PR":
        ok = sum(not c["results"][arm]["combined"]["missing"] for c in load("development")["evidence"])
        check("V4 development " + arm, ok, 9 if arm == "P" else 10)

    traces = load("retrieval")
    for c in traces:
        history = c["history"] if "history" in c else cases[c["id"]]["history"]
        for group in c["proof_options"]:
            validate(history, group)
        for arm in ("P0", "P1"):
            for stage in ("entry", "wait", "late_tool"):
                validate(history, c[arm][stage])
    for tier, expected in (("old", (8, 10, 10, 9, 11, 11)), ("room", (2, 3, 3, 4, 4, 4)),
                           ("crowd", (0, 0, 3, 0, 0, 3)), ("high", (0, 0, 7, 0, 0, 3))):
        group = [c for c in traces if c.get("tier", "old").startswith(tier) and any(c["proof_options"])]
        counts = []
        for arm in ("P0", "P1"):
            for n in (1, 2, 3):
                fields = ("entry", "wait", "late_tool")[:n]
                counts.append(sum(complete(c["proof_options"], sum((c[arm][f] for f in fields), []))
                                  for c in group))
        check("P0/P1 " + tier, tuple(counts), expected)
    for arm, expected in zip("ABCD", (1, 1, 3, 17)):
        group = [c["readers"][arm] for c in traces if "readers" in c]
        check("retrieval " + arm, (len(group), sum(r["grounded"] for r in group)), (19, expected))

    paper = load("recognition")
    for c in paper:
        for group in c["proof_options"]:
            validate(c["history"], group)
        for r in c["ratings"].values():
            validate(c["history"], r["refs"])
    for arm, expected in (("R", 1), ("P", 0), ("T", 2)):
        ratings = {c["id"]: c["ratings"][arm]["grounded"] for c in paper}
        check("recognition pairs " + arm, sum(all(ratings[str(i)+s] for s in "xy")
                                              for i in range(1, 7)), expected)
    changes = [(c["id"], arm) for c in paper for arm in "RT"
               if c["ratings"][arm]["choice"] != c["ratings"][arm]["retest"]["first"]]
    check("reader retest change", changes, [("6x", "T")])


if __name__ == "__main__":
    check("V1 alternatives", sum(len(r) - 1 for r in load("v1")["topics"]), 24)
    v2()
    v3()
    v4()
