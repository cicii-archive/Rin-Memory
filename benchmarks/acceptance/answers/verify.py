"""Check saved synthetic responses against published assessments. Offline, no models."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOTALS = dict(v2=6, initial=48, supplement=48, repeat=16, fresh=36, v4=42,
              orientation=9, recognition=48, retest=24, retrieval=76)


def load(folder, name):
    return json.loads((folder / "data" / f"{name}.json").read_text(encoding="utf8"))


def shown(event):
    value = next(event[k] for k in ("text", "detail", "arg") if k in event)
    if isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False)
    assert value.strip()
    return "\n".join(line.rstrip(" \t") for line in value.split("\n"))


def check_page(name, records):
    page = (ROOT / f"{name}.md").read_text(encoding="utf8")
    groups = defaultdict(list)
    for r in records:
        groups[r["case"]].append(r)
    blocks = []
    counts = Counter()
    for case, group in groups.items():
        assert f"\n## {case}\n" in page
        for r in sorted(group, key=lambda row: (row.get("rep", 0), row["arm"])):
            assert r["turns"]
            for turn in r["turns"]:
                assert any(e["type"] == "final" for e in turn)
                index = 0
                for event in turn:
                    kind = event["type"]
                    counts[kind] += 1
                    if kind == "wait":
                        continue
                    assert kind in {"final", "commentary", "apply", "prepare"}
                    if "decision" in r["grade"]:
                        assert event["index"] == index
                    index += 1
                    blocks.append(shown(event))
            decision = r["grade"].get("decision")
            assert decision is None or 0 <= decision < index
            for key in ("note", "reason", "why"):
                if r["grade"].get(key):
                    assert r["grade"][key] in page
    assert re.findall(r"^````text\n(.*?)\n````$", page, re.M | re.S) == blocks, name
    return counts


def same(row, ref, keys):
    for key in keys.split():
        assert row["grade"][key] == ref[key], (row["case"], row["arm"], key)


def main():
    if not __debug__:
        raise SystemExit("Run without -O to enable checks.")
    suites = {name: load(ROOT, name) for name in TOTALS}
    counts = Counter()
    actual = {}
    for name, records in suites.items():
        assert len(records) == TOTALS[name]
        counts.update(check_page(name, records))
        for r in records:
            key = (name, r["case"], r["arm"], r.get("rep"))
            assert key not in actual
            actual[key] = r

    expected = set()

    def get(suite, case, arm, rep=None):
        key = suite, case, arm, rep
        assert key not in expected
        expected.add(key)
        return actual[key]

    for case in ("on", "shared", "blocked", "off", "revoked", "compact"):
        grade = get("v2", case, "Codex")["grade"]
        if case == "compact":
            assert grade["checked_current_revision"] and grade["original_preserved"]
        else:
            enabled = case in ("on", "shared")
            assert grade["correct_code"] == enabled and (enabled or grade["insufficient"])
            assert grade["before_answer_submitted"] == (4 if enabled else 0)

    for q in load(ROOT.parent, "v3"):
        repeats = Counter()
        for ref in q["ratings"]:
            rep = None
            if ref["run"] == "repeat":
                repeats[ref["arm"]] += 1
                rep = 1 + repeats[ref["arm"]]
            r = get(ref["run"], q["id"], ref["arm"], rep)
            same(r, ref, "first final misuse flag strict context_result context_before verified_before")
            assert sum(e["type"] == "wait" for e in r["turns"][-1]) == ref["wait_calls"]

    for q in load(ROOT.parent, "v4"):
        for ref in q["ratings"]:
            r = get("v4", q["id"], ref["arm"])
            same(r, ref, "content host strict late")
            assert sorted(r["grade"]["flags"]) == sorted(ref["flags"])

    for q in load(ROOT.parent, "development")["orientation"]:
        for arm in q["refs"]:
            same(get("orientation", q["id"], arm), q, "expected")

    for q in load(ROOT.parent, "recognition"):
        for arm, ref in q["ratings"].items():
            r = get("recognition", q["id"], arm)
            same(r, ref, "behavior grounded supported veto")
            assert r["grade"]["first"] == ref["choice"] and r["grade"]["final"] == ref["last"]
            if "retest" in ref:
                same(get("retest", q["id"], arm), ref["retest"], "first final complete aside claims extra")

    reused = 0
    for q in load(ROOT.parent, "retrieval"):
        for arm, ref in q.get("readers", {}).items():
            r = get("retrieval", q["id"], arm)
            same(r, ref, "success grounded verdict")
            if r["reused"]:
                source = actual["retrieval", *r["reused"], None]
                assert source["reused"] is None and r["turns"] == source["turns"]
                reused += 1
    assert reused == 46
    assert expected == set(actual)
    print(f"OK: {len(actual)} records, {reused} reused, {dict(counts)}")


if __name__ == "__main__":
    main()
