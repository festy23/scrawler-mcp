import unittest

from scrawler_mcp.render.layout import DIAGRAM_CLEARANCE, FitError, PageLayout
from scrawler_mcp.domain.ink import InkCache
from scrawler_mcp.domain.content import Figure, Part, Row
from scrawler_mcp.domain.document import Block


class FigureLayoutTests(unittest.TestCase):
    def layout(self, figure, count=1):
        item = {"width": 35, "height": 12, "baseline": 9}
        page = PageLayout(
            InkCache.model_validate({"items": {"text": {"word": [item]}}}),
            1,
            7,
            15,
            0.3,
            2,
        )
        rows = tuple(
            Row((Part("text", "word"),), break_before=True)
            for _ in range(count)
        )
        page.block(
            0,
            Block(
                figure.anchor if figure else "A",
                "setup",
                rows[:1],
                figure=figure,
            ),
        )
        if count > 1:
            page.block(1, Block("next", "calculation", rows[1:]))
        return page

    def test_fixed_figure_does_not_push_next_block_below_it(self):
        figure = Figure("F", "B", after="block_start", height_mm=45)
        page = self.layout(figure, 18)
        x0, y0, x1, y1 = page.diagrams[0]
        next_rows = [row for row in page.rows if row["block"] == 1]
        self.assertLess(next_rows[0]["bounds_mm"][1], y1)
        self.assertGreater(next_rows[-1]["bounds_mm"][1], y1)
        for row in next_rows:
            left, top, right, bottom = row["bounds_mm"]
            if top < y1 and bottom > y0:
                self.assertLessEqual(right, x0 - DIAGRAM_CLEARANCE + 0.001)
        page.verify()

    def test_short_text_geometry_is_unchanged_by_figure(self):
        figure = Figure("F", "B", after="block_start", height_mm=45)
        plain = self.layout(None, 18)
        with_figure = self.layout(figure, 18)
        self.assertEqual(plain.rows, with_figure.rows)
        self.assertEqual(plain.bottom, with_figure.bottom)

    def test_auto_minimum_height_does_not_add_paragraph_spacing(self):
        figure = Figure("F", "B", after="block_start", min_height_mm=40)
        with_figure = self.layout(figure, 4)
        self.assertEqual(self.layout(None, 4).rows, with_figure.rows)
        _, top, _, bottom = with_figure.diagrams[0]
        self.assertAlmostEqual(bottom - top, 40)
        self.assertLess(with_figure.bottom, bottom)
        with_figure.verify()

    def test_row_recovers_its_indent_and_contents_below_the_figure(self):
        cache = {
            "text": {
                "setup": [{"width": 45, "height": 30, "baseline": 20}],
                "word": [{"width": 35, "height": 12, "baseline": 6}],
                "phrase": [{"width": 80, "height": 12, "baseline": 6}],
            }
        }
        setup = Row((Part("text", "setup"),))
        first = Row((Part("text", "word"),), break_before=True)
        for width_pct, words in ((33, ("word",)), (60, ("phrase",) * 4)):
            with self.subTest(width_pct=width_pct):
                page = PageLayout(
                    InkCache.model_validate({"items": cache}), 1, 0, 15, 0.3, 2
                )
                figure = Figure(
                    "F",
                    "B",
                    after="block_start",
                    side="left",
                    width_pct=width_pct,
                    height_mm=16,
                )
                next_row = Row(
                    tuple(Part("text", word) for word in words),
                    break_before=True,
                )
                page.block(0, Block("B", "setup", (setup,), figure=figure))
                page.block(1, Block("next", "calculation", (first, next_row)))

                _, _, figure_right, figure_bottom = page.diagrams[0]
                first_left, first_top, _, _ = page.rows[1]["bounds_mm"]
                next_left, next_top, _, _ = page.rows[2]["bounds_mm"]
                self.assertGreaterEqual(
                    first_left, figure_right + DIAGRAM_CLEARANCE
                )
                self.assertLess(first_top, figure_bottom)
                self.assertLess(next_left, figure_right)
                self.assertAlmostEqual(next_top, figure_bottom)
                self.assertEqual(
                    [row["text"] for row in page.rows],
                    ["setup", "word", " ".join(words)],
                )
                page.verify()

    def test_overlapping_figures_report_both_ids(self):
        row = Row((Part("text", "word"),))
        first = Figure(
            "first", "A", after="block_start", side="left", height_mm=40
        )
        figures = (
            Figure(
                "second", "B", after="block_start", side="left", height_mm=40
            ),
            Figure(
                "second",
                "B",
                after="block_start",
                side="left",
                min_height_mm=0,
            ),
            Figure(
                "second",
                "B",
                after="block_start",
                side="right",
                width_pct=80,
                height_mm=40,
            ),
        )
        for second in figures:
            with self.subTest(figure=second):
                page = self.layout(first)
                with self.assertRaisesRegex(
                    FitError, "'first' and 'second' overlap"
                ):
                    page.block(
                        1, Block("B", "calculation", (row,), figure=second)
                    )

    def test_disjoint_figures_on_opposite_sides_can_share_a_vertical_band(
        self,
    ):
        row = Row((Part("text", "word"),))
        first = Figure(
            "first", "A", after="block_start", side="left", height_mm=40
        )
        second = Figure(
            "second", "B", after="block_start", side="right", height_mm=40
        )
        page = self.layout(first)
        page.block(1, Block("B", "calculation", (row,), figure=second))

        first_box, second_box = page.diagrams
        self.assertLess(second_box[1], first_box[3])
        self.assertLess(first_box[2], second_box[0])
        page.verify()

    def test_auto_figure_with_zero_minimum_and_no_body_has_no_empty_rectangle(
        self,
    ):
        item = {"width": 35, "height": 12, "baseline": 9}
        page = PageLayout(
            InkCache.model_validate({"items": {"text": {"word": [item]}}}),
            1,
            7,
            15,
            0.3,
            2,
        )
        heading = Row((Part("text", "word"),), number=True)
        figure = Figure("F", "B", min_height_mm=0)
        page.block(0, Block("B", "setup", (heading,), figure=figure))
        self.assertEqual(page.diagrams, [])
        page.verify()

    def test_long_rows_wrap_alongside_and_use_full_width_below(self):
        item = {"width": 128, "height": 12, "baseline": 9}
        row = Row(
            tuple(Part("text", str(i)) for i in range(4)), break_before=True
        )
        cache = {"text": {str(i): [item] for i in range(4)}}
        for side in ("left", "right"):
            with self.subTest(side=side):
                page = PageLayout(
                    InkCache.model_validate({"items": cache}), 1, 7, 15, 0.3, 2
                )
                figure = Figure(
                    "F", "B", after="block_start", side=side, height_mm=27
                )
                page.block(0, Block("B", "setup", (row,), figure=figure))
                page.block(1, Block("next", "calculation", (row,) * 6))
                page.verify()
                left, top, right, bottom = page.diagrams[0]
                alongside = [
                    r
                    for r in page.rows
                    if r["bounds_mm"][1] < bottom and r["bounds_mm"][3] > top
                ]
                below = [r for r in page.rows if r["bounds_mm"][1] >= bottom]
                self.assertTrue(any(r["block"] == 1 for r in alongside))
                self.assertTrue(
                    all(len(r["text"].split()) < 4 for r in alongside)
                )
                self.assertTrue(any(r["text"] == "0 1 2 3" for r in below))
                if side == "right":
                    self.assertTrue(
                        any(r["bounds_mm"][2] > left for r in below)
                    )
                else:
                    self.assertTrue(
                        any(r["bounds_mm"][0] < right for r in below)
                    )
                self.assertEqual(
                    " ".join(r["text"] for r in page.rows).split(),
                    list("0123") * 7,
                )

    def test_formula_continuation_can_wrap_beside_figure(self):
        item = {"height": 12, "baseline": 9}
        cache = {
            "math": {
                "a=b": [{**item, "width": 480}],
                "a": [{**item, "width": 300}],
                "=b": [{**item, "width": 325}],
            }
        }
        page = PageLayout(
            InkCache.model_validate({"items": cache}), 1, 7, 15, 0.3, 2
        )
        figure = Figure("F", "B", after="block_start", height_mm=40)
        row = Row((Part("math", "a=b", continuation=("a", "=b")),))
        page.block(0, Block("B", "setup", (row,), figure=figure))
        self.assertEqual([r["text"] for r in page.rows], ["a", "=b"])
        self.assertLess(page.bottom, page.diagrams[0][3])
        page.verify()

    def test_full_width_figure_puts_its_caption_below_the_white_band(self):
        figure = Figure(
            "F",
            "B",
            after="block_start",
            side="full",
            width_pct=100,
            min_height_mm=40,
        )
        page = self.layout(figure, 4)
        self.assertEqual(page.diagrams, [(15, 15, 195, 55)])
        self.assertGreater(min(row["bounds_mm"][1] for row in page.rows), 55)
        page.verify()

    def test_full_width_figure_starts_below_a_task_number(self):
        item = {"width": 35, "height": 12, "baseline": 9}
        page = PageLayout(
            InkCache.model_validate({"items": {"text": {"word": [item]}}}),
            1,
            7,
            15,
            0.3,
            2,
        )
        rows = (
            Row((Part("text", "word"),), number=True),
            Row((Part("text", "word"),)),
        )
        figure = Figure("F", "B", side="full", width_pct=100, height_mm=40)
        page.block(0, Block("B", "setup", rows, figure=figure))
        _, top, _, bottom = page.diagrams[0]
        self.assertLess(page.rows[0]["bounds_mm"][3], top)
        self.assertGreater(page.rows[1]["bounds_mm"][1], bottom)
        page.verify()


if __name__ == "__main__":
    unittest.main()
