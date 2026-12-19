import unittest
from typing import override

from scrawler_mcp.render.layout import FitError, layout
from scrawler_mcp.render.paginate import paginate
from scrawler_mcp.domain.ink import InkCache
from scrawler_mcp.domain.content import Figure, Part, Row
from scrawler_mcp.domain.document import Block, BlockRole


class PaginationTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.seed = 42
        self.margin = 6
        self.cache = InkCache.model_validate({
            "items": {
                "text": {"word": [{"width": 30, "height": 18, "baseline": 12}]}
            }
        })
        self.row = Row((Part("text", "word"),), break_before=True)

    def blocks(self, count, rows=4):
        return [
            Block(f"B{i}", "calculation", (self.row,) * rows)
            for i in range(count)
        ]

    def paginate(self, blocks, **options):
        return paginate(blocks, self.cache, self.seed, self.margin, **options)

    def test_auto_prefers_full_size_and_balances_remaining_content(self):
        blocks = self.blocks(13)
        plan = self.paginate(blocks, check_seeds=1)
        pages = [page.blocks for page in plan.document.pages]
        self.assertEqual(len(pages), 2)
        self.assertEqual(
            (plan.scale.size_factor, plan.scale.density), (1.0, 1.0)
        )
        self.assertLessEqual(abs(len(pages[0]) - len(pages[1])), 1)
        self.assertEqual([block for page in pages for block in page], blocks)

    def test_exact_count_uses_one_size_and_density_for_all_checked_seeds(self):
        blocks = self.blocks(12)
        plan = self.paginate(blocks, page_count=1, check_seeds=3)
        self.assertEqual(
            [list(page.blocks) for page in plan.document.pages], [blocks]
        )
        self.assertLess(plan.scale.size_factor, 1.0)
        self.assertGreaterEqual(plan.scale.size_factor, 0.76)
        primary = self.paginate(blocks, page_count=1)
        self.assertEqual(primary.document, plan.document)
        self.assertGreater(primary.scale.size_factor, plan.scale.size_factor)
        with self.assertRaises(FitError):
            for seed in range(self.seed + 1, self.seed + 4):
                layout(
                    plan.document,
                    self.cache,
                    seed,
                    self.margin,
                    fixed=primary.scale,
                )
        for seed in range(self.seed, self.seed + 4):
            placed, exported_size = layout(
                plan.document, self.cache, seed, self.margin, fixed=plan.scale
            )
            self.assertEqual(exported_size, plan.scale.size_factor)
            self.assertEqual(placed[0].density, plan.scale.density)

    def test_exact_count_respects_the_configured_floor(self):
        with self.assertRaisesRegex(
            FitError,
            r"exactly 1 A4 pages at size factor 0\.99.*seed 42, block",
        ):
            self.paginate(self.blocks(12), page_count=1, min_size_factor=0.99)

    def test_unbreakable_task_number_stays_with_its_content(self):
        heading = Block(
            "Heading", "setup", (Row((Part("text", "word"),), number=True),)
        )
        blocks = [heading, *self.blocks(2)]
        plan = self.paginate(blocks, page_count=2)
        self.assertEqual(
            [list(page.blocks) for page in plan.document.pages],
            [blocks[:2], blocks[2:]],
        )
        with self.assertRaisesRegex(FitError, r"at most 2 groups"):
            self.paginate(blocks, page_count=3)

    def test_full_width_figure_survives_as_its_own_page(self):
        before, after = self.blocks(2)
        figure = Figure(
            "F",
            "Picture",
            after="block_start",
            side="full",
            width_pct=100,
            height_mm=280,
        )
        picture = Block(id="Picture", role="figure", figure=figure)
        plan = self.paginate([before, picture, after])
        self.assertEqual(
            [list(page.blocks) for page in plan.document.pages],
            [[before], [picture], [after]],
        )
        placed, _ = layout(
            plan.document, self.cache, self.seed, self.margin, fixed=plan.scale
        )
        self.assertEqual(placed[1].diagrams, [(6, 6, 204, 286)])
        self.assertFalse(placed[1].rows)

    def test_continuation_does_not_override_an_equally_balanced_natural_break(
        self,
    ):
        roles: tuple[BlockRole, ...] = (
            "setup",
            "continuation",
            "continuation",
            "calculation",
        )
        blocks = [
            Block(f"B{i}", role, (self.row,) * 2)
            for i, role in enumerate(roles)
        ]
        plan = self.paginate(blocks, page_count=2)
        self.assertEqual(
            [list(page.blocks) for page in plan.document.pages],
            [blocks[:3], blocks[3:]],
        )


if __name__ == "__main__":
    unittest.main()
