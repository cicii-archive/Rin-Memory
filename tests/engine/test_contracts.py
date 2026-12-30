import random
import unittest

from rin2.schema import normalize_cue, parse_object, validate_graph, validate_step
from rin2.spans import choose_span, group_order, unseen

_MISSING = object()


class SchemaContractTests(unittest.TestCase):
    def _event(self, source_ids=_MISSING, cues=_MISSING, tag=_MISSING):
        return {
            "source_ids": ["m1"] if source_ids is _MISSING else source_ids,
            "cues": ["c"] if cues is _MISSING else cues,
            "tag": "t" if tag is _MISSING else tag,
        }

    def test_parse_object_valid_and_limits(self):
        self.assertEqual(parse_object("{}"), {})
        self.assertEqual(
            parse_object('{"a": [1, 2], "b": {"c": "叶子"}}'),
            {"a": [1, 2], "b": {"c": "叶子"}},
        )
        self.assertEqual(parse_object(' \n {"a": 1} \t'), {"a": 1})

        exact = '{"a":"' + "x" * 65528 + '"}'
        self.assertEqual(len(exact.encode("utf-8")), 65536)
        self.assertEqual(parse_object(exact), {"a": "x" * 65528})

        too_long = '{"a":"' + "x" * 65529 + '"}'
        self.assertEqual(len(too_long.encode("utf-8")), 65537)
        with self.assertRaises(ValueError):
            parse_object(too_long)

        multibyte = '{"a":"' + "é" * 32766 + '"}'
        self.assertLess(len(multibyte), 65536)
        self.assertGreater(len(multibyte.encode("utf-8")), 65536)
        with self.assertRaises(ValueError):
            parse_object(multibyte)

    def test_parse_object_rejects_malformed_and_unsafe_json(self):
        bad_cases = [
            "",
            "   ",
            "[]",
            "null",
            "1",
            '"x"',
            "true",
            '{"a":1,}',
            "{'a':1}",
            '{"a":}',
            '{"a":1,"a":2}',
            '{"a":{"b":1,"b":2}}',
            '{"a":1,"\\u0061":2}',
            '{"a": NaN}',
            '{"a": Infinity}',
            '{"a": -Infinity}',
            '{"a": 1e9999}',
            '{"a": -1e9999}',
            '```json\n{"a":1}\n```',
            '```\n{}\n```',
        ]
        for text in bad_cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    parse_object(text)

    def test_parse_object_rejects_malicious_types(self):
        for value in (
            None,
            True,
            1,
            1.0,
            b"{}",
            bytearray(b"{}"),
            [],
            {},
            object(),
        ):
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    parse_object(value)

    def test_normalize_cue(self):
        cases = {
            "  ＡＢＣ１２３！？／  ": "abc123!?/",
            "  Foo\t\n  BAR  ": "foo bar",
            "Ａ\u3000Ｂ": "a b",
            "叶子 / LEAF → 更换": "叶子 / leaf → 更换",
            "ÄBC": "äbc",
            "": "",
            " \t\n\u3000 ": "",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(normalize_cue(source), expected)

    def test_validate_graph_accepts_valid_events(self):
        events = [
            self._event(["m1", "m2"], ["ab", "叶子"], "提议更换叶子"),
            self._event(["m2", "m3"], ["cue"], "t"),
        ]
        obj = {"events": events}
        result = validate_graph(obj, ["m1", "m2", "m3"])
        self.assertIsInstance(result, list)
        self.assertEqual(result, events)

        self.assertEqual(validate_graph({"events": []}, []), [])

        valid_ctx = self._event(["m1", "m2", "m3"], ["c"], "t")
        self.assertEqual(
            validate_graph(
                {"events": [valid_ctx]},
                ["m1", "m2", "m3"],
                context={"m1", "m2"},
            ),
            [valid_ctx],
        )

        prefix_ctx = self._event(["m2", "m3"], ["c"], "t")
        self.assertEqual(
            validate_graph(
                {"events": [prefix_ctx]},
                ["m1", "m2", "m3"],
                context={"m2"},
            ),
            [prefix_ctx],
        )

        no_ctx_sources = self._event(["m2", "m3"], ["c"], "t")
        self.assertEqual(
            validate_graph(
                {"events": [no_ctx_sources]},
                ["m1", "m2", "m3"],
                context={"m1"},
            ),
            [no_ctx_sources],
        )

        events24 = [self._event(["m1"], ["c"], str(i)) for i in range(24)]
        self.assertEqual(
            len(validate_graph({"events": events24}, ["m1"])),
            24,
        )

        self.assertEqual(
            len(validate_graph({"events": [self._event(cues=["a" * 48])]}, ["m1"])),
            1,
        )
        self.assertEqual(
            len(
                validate_graph(
                    {"events": [self._event(cues=[f"c{i}" for i in range(8)])]},
                    ["m1"],
                )
            ),
            1,
        )
        self.assertEqual(
            len(validate_graph({"events": [self._event(tag="t" * 180)]}, ["m1"])),
            1,
        )
        self.assertEqual(
            len(validate_graph({"events": [self._event(tag="a b")]}, ["m1"])),
            1,
        )

    def test_validate_graph_rejects_invalid_structure(self):
        bad_objs = [
            None,
            [],
            "x",
            1,
            True,
            {},
            {"events": [], "extra": 1},
            {"events": None},
            {"events": ()},
            {"events": "x"},
            {"events": {}},
        ]
        for obj in bad_objs:
            with self.subTest(obj=repr(obj)):
                with self.assertRaises(ValueError):
                    validate_graph(obj, ["m1"])

        valid_event = self._event()
        bad_events = [
            None,
            [],
            "x",
            1,
            True,
            {"source_ids": ["m1"], "cues": ["c"]},
            {"source_ids": ["m1"], "tag": "t"},
            {"cues": ["c"], "tag": "t"},
            {**valid_event, "extra": 1},
        ]
        for event in bad_events:
            with self.subTest(event=repr(event)):
                with self.assertRaises(ValueError):
                    validate_graph({"events": [event]}, ["m1"])

    def test_validate_graph_rejects_25_events(self):
        events = [self._event(["m1"], ["c"], str(i)) for i in range(25)]
        with self.assertRaises(ValueError):
            validate_graph({"events": events}, ["m1"])

    def test_validate_graph_rejects_invalid_source_ids(self):
        bad_values = [
            [],
            ["m1", "m1"],
            ["m3"],
            ["m2", "m1"],
            None,
            "m1",
            1,
            ("m1",),
            [1],
            [None],
            [True],
        ]
        for value in bad_values:
            with self.subTest(source_ids=repr(value)):
                event = self._event(source_ids=value)
                with self.assertRaises(ValueError):
                    validate_graph({"events": [event]}, ["m1", "m2"])

        all_context = self._event(["m1", "m2"], ["c"], "t")
        with self.assertRaises(ValueError):
            validate_graph(
                {"events": [all_context]},
                ["m1", "m2"],
                context={"m1", "m2"},
            )

        unknown_context = self._event(["m1", "m2"], ["c"], "t")
        with self.assertRaises(ValueError):
            validate_graph(
                {"events": [unknown_context]},
                ["m1", "m2"],
                context={"m3"},
            )

    def test_validate_graph_rejects_invalid_cues(self):
        bad_values = [
            [],
            ["AB", "ab"],
            ["ＡＢ", "ab"],
            ["a  b", "a b"],
            [" \t "],
            ["a" * 49],
            [f"c{i}" for i in range(9)],
            None,
            "c",
            1,
            ("c",),
            [1],
            [None],
            [True],
        ]
        for value in bad_values:
            with self.subTest(cues=repr(value)):
                event = self._event(cues=value)
                with self.assertRaises(ValueError):
                    validate_graph({"events": [event]}, ["m1"])

    def test_validate_graph_rejects_invalid_tags(self):
        bad_values = [
            "",
            "   ",
            " tag",
            "tag ",
            "a\nb",
            "a\x00b",
            "a\x7fb",
            "t" * 181,
            None,
            1,
            ["t"],
            True,
        ]
        for value in bad_values:
            with self.subTest(tag=repr(value)):
                event = self._event(tag=value)
                with self.assertRaises(ValueError):
                    validate_graph({"events": [event]}, ["m1"])

    def test_validate_step_accepts_valid_inputs(self):
        result = validate_step(
            {"select": ["m1", "m2"], "expand": ["m1"]},
            {"m1", "m2", "m3"},
        )
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)
        self.assertIsInstance(result[0], list)
        self.assertIsInstance(result[1], list)
        self.assertEqual(result, (["m1", "m2"], ["m1"]))

        self.assertEqual(
            validate_step({"select": [], "expand": []}, set()),
            ([], []),
        )
        self.assertEqual(
            validate_step({"select": [], "expand": []}, {"m1"}),
            ([], []),
        )

        ids20 = [f"m{i}" for i in range(20)]
        offered20 = set(ids20)
        self.assertEqual(
            validate_step(
                {"select": ids20, "expand": list(reversed(ids20))},
                offered20,
            ),
            (ids20, list(reversed(ids20))),
        )

    def test_validate_step_rejects_invalid_structure(self):
        bad_objs = [
            None,
            [],
            "x",
            1,
            True,
            {},
            {"select": []},
            {"expand": []},
            {"select": [], "expand": [], "extra": 1},
            {"select": None, "expand": []},
            {"select": [], "expand": "m1"},
            {"select": (), "expand": []},
            {"select": [], "expand": 1},
        ]
        for obj in bad_objs:
            with self.subTest(obj=repr(obj)):
                with self.assertRaises(ValueError):
                    validate_step(obj, {"m1"})

    def test_validate_step_rejects_invalid_lists(self):
        ids21 = [f"m{i}" for i in range(21)]
        offered21 = set(ids21)
        for field in ("select", "expand"):
            obj = {"select": [], "expand": []}
            obj[field] = ids21
            with self.subTest(field=field, length=21):
                with self.assertRaises(ValueError):
                    validate_step(obj, offered21)

        for field in ("select", "expand"):
            for value in (
                ["m1", "m1"],
                ["m2"],
                [None],
                [1],
                [True],
                [["m1"]],
            ):
                obj = {"select": [], "expand": []}
                obj[field] = value
                with self.subTest(field=field, value=repr(value)):
                    with self.assertRaises(ValueError):
                        validate_step(obj, {"m1"})


class SpansContractTests(unittest.TestCase):
    @staticmethod
    def _reference_unseen(length, ranges):
        covered = [False] * length
        for start, end in ranges:
            for pos in range(start, end):
                covered[pos] = True
        result = []
        pos = 0
        while pos < length:
            if covered[pos]:
                pos += 1
                continue
            end = pos
            while end < length and not covered[end]:
                end += 1
            result.append((pos, end))
            pos = end
        return result

    def _assert_unseen(self, length, ranges, expected):
        result = unseen(length, ranges)
        self.assertIsInstance(result, list)
        self.assertEqual([tuple(item) for item in result], expected)

    def test_unseen_basic_and_interval_merging(self):
        self._assert_unseen(0, [], [])
        self._assert_unseen(5, [], [(0, 5)])
        self._assert_unseen(5, [(0, 5)], [])
        self._assert_unseen(5, [(1, 3)], [(0, 1), (3, 5)])
        self._assert_unseen(5, [(5, 5)], [(0, 5)])
        self._assert_unseen(10, [(5, 8), (0, 3), (2, 6)], [(8, 10)])
        self._assert_unseen(10, [(3, 5), (0, 4), (2, 2)], [(5, 10)])
        self._assert_unseen(6, [(4, 6), (0, 2)], [(2, 4)])
        self._assert_unseen(8, [(0, 2), (2, 4), (4, 4)], [(4, 8)])

        generator = ((start, end) for start, end in ((4, 6), (0, 2)))
        self._assert_unseen(6, generator, [(2, 4)])

    def test_unseen_rejects_invalid_intervals(self):
        bad_ranges = [
            [(-1, 2)],
            [(3, 6)],
            [(6, 6)],
            [(4, 2)],
            [(-1, -1)],
            [(0, 2), (5, 4)],
        ]
        for ranges in bad_ranges:
            with self.subTest(ranges=ranges):
                with self.assertRaises(ValueError):
                    unseen(5, ranges)

    def test_unseen_matches_deterministic_random_reference(self):
        rng = random.Random(0xC0FFEE)
        for case in range(200):
            length = rng.randint(0, 30)
            ranges = []
            for _ in range(rng.randint(0, 12)):
                start = rng.randint(0, length)
                end = rng.randint(start, length)
                ranges.append((start, end))
            expected = self._reference_unseen(length, ranges)
            with self.subTest(case=case, length=length, ranges=ranges):
                self._assert_unseen(length, ranges, expected)

    def test_choose_span_fallback_first_gap(self):
        self.assertEqual(choose_span("abcdef", [], 3), (0, 3))
        self.assertEqual(choose_span("abcdef", [(0, 2)], 3), (2, 5))
        self.assertEqual(choose_span("abcdefghij", [(2, 8)], 4), (0, 2))
        self.assertEqual(choose_span("abcdef", [(2, 4)], 100), (0, 2))
        self.assertEqual(choose_span("abcdef", [(0, 2), (4, 6)], 5), (2, 4))
        self.assertEqual(choose_span("abcdefgh", [(5, 8), (0, 2), (1, 3)], 3), (3, 5))
        self.assertEqual(choose_span("abcd", [(0, 1)], 1), (1, 2))

        self.assertIsNone(choose_span("abc", [(0, 3)], 5))
        self.assertIsNone(choose_span("", [], 5))
        self.assertIsNone(choose_span("abc", [(0, 3)], 5, anchors=("b",)))

    def test_choose_span_prioritizes_feasible_anchor(self):
        self.assertEqual(
            choose_span(
                "abcdefghijkl",
                [(0, 2), (5, 7)],
                3,
                anchors=("ijk",),
            ),
            (8, 11),
        )

        span = choose_span("abcdefghij", [], 4, anchors=("fg",))
        self.assertIsNotNone(span)
        self.assertIsInstance(span, tuple)
        self.assertEqual(len(span), 2)
        start, end = span
        self.assertIsInstance(start, int)
        self.assertIsInstance(end, int)
        self.assertLessEqual(start, 5)
        self.assertGreaterEqual(end, 7)
        self.assertLessEqual(end - start, 4)
        self.assertTrue(0 <= start < end <= 10)

    def test_choose_span_ignores_unaccommodatable_anchor(self):
        self.assertEqual(
            choose_span(
                "abcdefghijkl",
                [(0, 4)],
                3,
                anchors=("fghi",),
            ),
            (4, 7),
        )
        self.assertEqual(
            choose_span(
                "abcdefghijkl",
                [(0, 2), (5, 7)],
                3,
                anchors=("cdef", "ijk"),
            ),
            (8, 11),
        )

    def test_group_order(self):
        self.assertEqual(
            group_order(["m1", "m2", "m3", "m4", "m5"], ["m3"]),
            ["m3", "m1", "m5", "m4", "m2"],
        )
        self.assertEqual(
            group_order(["a", "b", "c", "d"], []),
            ["a", "d", "c", "b"],
        )
        self.assertEqual(
            group_order(["a", "b", "c", "d"], ["c", "a"]),
            ["c", "a", "d", "b"],
        )
        self.assertEqual(
            group_order(["a", "b", "c", "d"], ["c", "c", "a", "c"]),
            ["c", "a", "d", "b"],
        )
        self.assertEqual(
            group_order(["a", "b", "c", "d"], ["d", "a"]),
            ["d", "a", "c", "b"],
        )
        self.assertEqual(group_order([], []), [])
        self.assertEqual(group_order(["a"], []), ["a"])
        self.assertEqual(group_order(["a", "b"], []), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
