import unittest

from scrawler_mcp.render.layout import FitError, layout
from scrawler_mcp.render.paginate import paginate
from scrawler_mcp.source import Block, Figure, Part, Row


class PaginationTests(unittest.TestCase):
    def setUp(self):
        self.seed = 42
        self.margin = 6
        self.cache = {"text": {"word": [{"width": 30, "height": 18, "baseline": 12}]}}
        self.row = Row((Part("text", "word"),), break_before=True)

    def blocks(self, count, rows=4):
        return [Block("block", (self.row,) * rows, id=f"B{i}") for i in range(count)]

    def paginate(self, blocks, **options):
        return paginate(blocks, self.cache, self.seed, self.margin, **options)

    def test_auto_prefers_full_size_and_balances_remaining_content(self):
        blocks = self.blocks(13)
        pages, size, density = self.paginate(blocks, check_seeds=1)
        self.assertEqual(len(pages), 2)
        self.assertEqual((size, density), (1., 1.))
        self.assertLessEqual(abs(len(pages[0]) - len(pages[1])), 1)
        self.assertEqual([block for page in pages for block in page], blocks)

    def test_exact_count_uses_one_size_and_density_for_all_checked_seeds(self):
        blocks = self.blocks(12)
        pages, size, density = self.paginate(blocks, page_count=1, check_seeds=3)
        self.assertEqual(pages, [blocks])
        self.assertLess(size, 1.)
        self.assertGreaterEqual(size, .76)
        primary_pages, primary_size, primary_density = self.paginate(blocks, page_count=1)
        self.assertEqual(primary_pages, pages)
        self.assertGreater(primary_size, size)
        with self.assertRaises(FitError):
            for seed in range(self.seed + 1, self.seed + 4):
                layout(pages, self.cache, seed, self.margin, size_factor=primary_size, density=primary_density)
        for seed in range(self.seed, self.seed + 4):
            placed, exported_size = layout(pages, self.cache, seed, self.margin, size_factor=size, density=density)
            self.assertEqual(exported_size, size)
            self.assertEqual(placed[0].density, density)

    def test_exact_count_respects_the_configured_floor(self):
        with self.assertRaisesRegex(FitError, r"exactly 1 A4 pages at size factor 0\.99.*seed 42, block"):
            self.paginate(self.blocks(12), page_count=1, min_size_factor=.99)

    def test_unbreakable_task_number_stays_with_its_content(self):
        heading = Block("block", (Row((Part("text", "word"),), number=True),), id="Heading")
        blocks = [heading, *self.blocks(2)]
        pages, _, _ = self.paginate(blocks, page_count=2)
        self.assertEqual(pages, [blocks[:2], blocks[2:]])
        with self.assertRaisesRegex(FitError, r"at most 2 groups"):
            self.paginate(blocks, page_count=3)

    def test_full_width_figure_survives_as_its_own_page(self):
        before, after = self.blocks(2)
        figure = Figure("F", "Picture", after="block_start", side="full", width_pct=100, height_mm=280)
        picture = Block("block", id="Picture", role="figure", figure=figure)
        pages, size, density = self.paginate([before, picture, after])
        self.assertEqual(pages, [[before], [picture], [after]])
        placed, _ = layout(pages, self.cache, self.seed, self.margin, size_factor=size, density=density)
        self.assertEqual(placed[1].diagrams, [(6, 6, 204, 286)])
        self.assertFalse(placed[1].rows)

    def test_continuation_does_not_override_an_equally_balanced_natural_break(self):
        blocks = [
            Block("block", (self.row,) * 2, role=role, id=f"B{i}")
            for i, role in enumerate(("setup", "continuation", "continuation", "calculation"))
        ]
        pages, _, _ = self.paginate(blocks, page_count=2)
        self.assertEqual(pages, [blocks[:3], blocks[3:]])


if __name__ == "__main__":
    unittest.main()
