import unittest

from sources import parse


def _parse(markup: str, suffix: str = ".html"):
    return parse(markup.encode("utf-8"), suffix)


class HtmlBoundaryTests(unittest.TestCase):
    CONTAINERS = ("article", "section", "div", "li", "tr", "blockquote")

    def assert_check_error(self, markup, secret="绝密原文"):
        with self.assertRaises(ValueError) as ctx:
            _parse(markup)
        message = str(ctx.exception)
        self.assertIn("核对", message)
        self.assertNotIn(secret, message)

    def test_numbered_paragraph_keeps_only_own_segment(self):
        rows = _parse(
            '<p id="M01"><strong>甲</strong><a href="#x">乙</a><br><em>丙</em></p>'
            '<p id="M02">丁</p>'
        )
        self.assertEqual(
            rows,
            [
                (1, "未知", "甲乙\n丙", None),
                (2, "未知", "丁", None),
            ],
        )

    def test_numbered_containers_collect_internal_paragraphs(self):
        for tag in self.CONTAINERS:
            with self.subTest(tag=tag):
                rows = _parse(
                    f'<{tag} id="M01"><p>甲</p><p><strong>乙</strong></p></{tag}>'
                )
                self.assertEqual(rows, [(1, "未知", "甲\n\n乙", None)])

    def test_numbering_variants_and_htm_suffix(self):
        for markup, suffix in (
            ('<div id="msg-M01"><p>甲</p></div>', ".html"),
            ('<div data-message-id="1"><p>甲</p></div>', ".htm"),
        ):
            with self.subTest(suffix=suffix):
                rows = _parse(markup, suffix)
                self.assertEqual(rows, [(1, "未知", "甲", None)])

    def test_anchor_id_continues_to_eof(self):
        rows = _parse('<a id="M01"></a><p>甲</p><p>乙</p>')
        self.assertEqual(rows, [(1, "未知", "甲\n\n乙", None)])

    def test_anchor_name_and_msg_id_stop_at_next_number(self):
        rows = _parse(
            '<a name="M01"></a><p>甲</p>'
            '<p id="M02">乙</p>'
            '<a id="msg-M03"></a><p>丙</p>'
        )
        self.assertEqual(
            rows,
            [
                (1, "未知", "甲", None),
                (2, "未知", "乙", None),
                (3, "未知", "丙", None),
            ],
        )

    def test_ignored_noise_and_decorations(self):
        markup = """<!DOCTYPE html>
<html><head><title>绝密原文</title><style>.x{content:"绝密原文"}</style>
<script>var s = "绝密原文";</script></head><body>
<nav><p>绝密原文</p></nav>
<template><p>绝密原文</p></template>
<p id="M01">甲</p>
<!-- 绝密原文 -->
<hr>
<footer>绝密原文</footer>
<noscript><p>绝密原文</p></noscript>
</body></html>"""
        rows = _parse(markup)
        self.assertEqual(rows, [(1, "未知", "甲", None)])

    def test_speaker_and_stamp_handling_is_preserved(self):
        markup = (
            '<div id="M01" data-speaker="甲方" data-time="2024-01-02 03:04">'
            '<p>甲</p></div>'
            '<p id="M02"><span class="speaker">乙方</span>'
            '<time datetime="2024-01-02 04:05">时间</time><strong>乙</strong></p>'
        )
        self.assertEqual(_parse(markup), [
            (1, "甲方", "甲", "2024-01-02 03:04"),
            (2, "乙方", "乙", "2024-01-02 04:05"),
        ])

    def test_partial_archive_may_have_gaps(self):
        markup = '<p id="M02">甲</p><p id="M05">乙</p>'
        self.assertEqual(_parse(markup), [(2, "未知", "甲", None), (5, "未知", "乙", None)])

    def test_unowned_body_outside_numbered_elements_is_rejected(self):
        for markup in (
            '<p id="M01">甲</p><p>绝密原文</p>',
            '<div id="M01"><p>甲</p></div><p>绝密原文</p>',
            '<p>绝密原文</p><p id="M01">甲</p>',
            '<p id="M01">甲</p>绝密原文',
        ):
            with self.subTest(markup=markup):
                self.assert_check_error(markup)

    def test_empty_numbered_paragraph_does_not_borrow_next(self):
        for markup in (
            '<p id="M01"></p><p>绝密原文</p>',
            '<p id="M01"> \n\t </p><p>绝密原文</p>',
        ):
            with self.subTest(markup=markup):
                self.assert_check_error(markup)

    def test_nested_numbered_element_is_rejected(self):
        for markup in (
            '<div id="M01"><p>甲</p><p id="M02">绝密原文</p></div>',
            '<div id="M01"><p>甲</p><section data-message-id="2">'
            '<p>绝密原文</p></section></div>',
        ):
            with self.subTest(markup=markup):
                self.assert_check_error(markup)

    def test_missing_or_empty_body_is_rejected(self):
        for markup in (
            '<html><body></body></html>',
            '<a id="M01"></a>',
            '<div id="M01"></div>',
        ):
            with self.subTest(markup=markup):
                with self.assertRaises(ValueError):
                    _parse(markup)

    def test_duplicate_and_out_of_order_are_rejected(self):
        for markup in (
            '<p id="M01">甲</p><p id="M01">乙</p>',
            '<p id="M01">甲</p><div data-message-id="1"><p>乙</p></div>',
            '<p id="M02">甲</p><p id="M01">乙</p>',
        ):
            with self.subTest(markup=markup):
                with self.assertRaises(ValueError):
                    _parse(markup)


if __name__ == "__main__":
    unittest.main()
