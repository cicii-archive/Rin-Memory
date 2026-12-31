"""Score delivered character ranges, without loading the engine or any model."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISTANT = tuple(f"D{i}" for i in range(1, 9))
PAIRED = tuple(f"{i}{suffix}" for i in range(1, 5) for suffix in "ab")
NEGATIVE = ("N1", "N2", "N3", "N4")
IDS = DISTANT + NEGATIVE + PAIRED
ARMS = ("A", "B", "C", "D", "old", "new")


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def covers(needed, spans):
    if not needed:
        return None
    return all(any(i == j and lo <= start and end <= hi for j, lo, hi in spans)
               for i, start, end in needed)


def check(case, result):
    history = case["history"]
    valid = range(len(history))
    require(set(result) == {"first", "late", "bytes", "roots", "hops"}, "result fields")
    require(0 <= result["bytes"] <= 7200, "byte budget")
    for spans in (case["needed"], result["first"], result["late"]):
        for i, lo, hi in spans:
            require(all(type(x) is int for x in (i, lo, hi)) and i in valid
                    and 0 <= lo < hi <= len(history[i]["text"]), "invalid span")
    require(max(len(result["first"]), len(result["late"])) <= 5, "batch size")
    require(all(i in valid for i in result["roots"]), "root")
    require(len(result["hops"]) <= 3, "hop count")
    for hop in result["hops"]:
        require(set(hop) == {"offered", "selected", "expand", "view", "tokens"}, "hop fields")
        offered = set(hop["offered"])
        require(0 < len(offered) <= 20 and offered.issubset(valid), "offered")
        for field in ("selected", "expand"):
            require(set(hop[field]) <= offered, field)
        if hop["view"] is not None:
            i, before, after = hop["view"]
            require(i in offered and 0 <= before <= 10 and 0 <= after <= 10
                    and 1 <= before + after <= 19, "window")
        require(len(hop["tokens"]) == 2 and all(type(n) is int and n >= 0
                                               for n in hop["tokens"]), "usage")
    return covers(case["needed"], result["first"] + result["late"])


def summarize(folder):
    tables = {}
    for name in IDS:
        case = read(ROOT / "cases", name)
        require(bool(case["needed"]) == (name not in NEGATIVE), name + ": answer key")
        rows = read(folder, name)
        require(set(rows) == set(ARMS), name + ": missing or unknown arm")
        for arm, row in rows.items():
            try:
                check(case, row)
            except ValueError as exc:
                raise ValueError(f"{name}/{arm}: {exc}") from exc
        tables[name] = (case, rows)
    print("arm  distant  paired  negative-with-material  calls  retrieval-tokens  distant-hits")
    for arm in ARMS:
        hits = [k for k, (case, rows) in tables.items() if check(case, rows[arm])]
        distant = [k for k in hits if k in DISTANT]
        negatives = sum(bool(rows[arm]["first"] or rows[arm]["late"])
                        for k, (_, rows) in tables.items() if k in NEGATIVE)
        calls = [h for _, rows in tables.values() for h in rows[arm]["hops"]]
        tokens = sum(sum(h["tokens"]) for h in calls)
        print(f"{arm:4} {len(distant)}/8      {len(hits)-len(distant)}/8     "
              f"{negatives}/4                     {len(calls):3}   {tokens:6}            "
              + " ".join(distant))


def explain(folder, name):
    case = read(ROOT / "cases", name)
    print(name, case["question"])
    for i, msg in enumerate(case["history"]):
        print(i, msg["sid"], msg["phase"], msg["text"])
    print("needed", case["needed"])
    for arm, row in read(folder, name).items():
        ok = check(case, row)
        print(arm, "roots", row["roots"], "first", row["first"])
        for step, hop in enumerate(row["hops"], 1):
            print(" ", step, hop)
        print("  late", row["late"], "covered", ok)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--case", choices=IDS)
    args = parser.parse_args()
    summarize(args.results)
    if args.case:
        explain(args.results, args.case)
