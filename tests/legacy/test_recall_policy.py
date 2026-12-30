import unittest
import recall_policy


class RecallPolicyRouteTests(unittest.TestCase):
    def test_blank_and_covered_always_skip(self):
        cases = [
            ("", {}),
            (" \t\n", {}),
            ("接着做", {"covered": True}),
            ("我当时的原话是什么？", {"covered": True}),
            ("按上次约定执行", {"covered": True, "dependent": True}),
        ]
        for text, kwargs in cases:
            with self.subTest(text=text, **kwargs):
                self.assertEqual(recall_policy.route(text, **kwargs), "skip")

    def test_explicit_no_memory_request_beats_dependent(self):
        cases = [
            ("别查记忆，直接判断吧", True),
            ("不要翻旧记录，按这个处理", True),
            ("不要回忆，只给结论", True),
            ("只按本条，给个建议", True),
        ]
        for text, dependent in cases:
            with self.subTest(text=text, dependent=dependent):
                self.assertEqual(
                    recall_policy.route(text, dependent=dependent),
                    "skip",
                )

    def test_greeting_and_self_contained_topics_skip(self):
        cases = [
            "你好",
            "水的沸点是多少？",
            "昨天NBA湖人队对勇士队的比分是多少？",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(recall_policy.route(text), "skip")

    def test_explicit_cross_device_continuation_resumes(self):
        cases = [
            "测完了",
            "接着做",
            "那边进展如何",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(recall_policy.route(text), "resume")

    def test_score_query(self):
        text = "我们俩上次下棋的比分是多少？"
        with self.subTest(text=text):
            self.assertEqual(recall_policy.route(text), "score")

    def test_quote_query(self):
        text = "我当时的原话是什么？"
        with self.subTest(text=text):
            self.assertEqual(recall_policy.route(text), "quote")

    def test_explicit_recall_queries(self):
        cases = [
            "上次我们一起去的那家店叫什么名字？",
            "按上次约定执行",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(recall_policy.route(text), "recall")

    def test_dependent_fallback_is_recall(self):
        cases = [
            "这个默认值合理吗？",
            "你觉得这个方案怎么样？",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    recall_policy.route(text, dependent=True),
                    "recall",
                )

    def test_execution_request_without_recall_words_is_probe(self):
        text = "帮我排一下本期校刊"
        with self.subTest(text=text):
            self.assertEqual(recall_policy.route(text), "probe")


if __name__ == "__main__":
    unittest.main()
