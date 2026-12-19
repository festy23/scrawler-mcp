from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError

from scrawler_mcp.domain.ink import InkCache
from scrawler_mcp.domain.content import Figure, Part, Row
from scrawler_mcp.domain.document import Block, DiagramEnd, DiagramStart, Document, LegacyPage, LegacyText, Page
from scrawler_mcp.domain.layout import LayoutScale
from scrawler_mcp.pdf.markup import Section, markup
from scrawler_mcp.render.paginate import paginate
from scrawler_mcp.source import parse_marked_page, parse_sources


class ContentTests(unittest.TestCase):
    def test_fragment_kind_content_and_spacing(self):
        for args in (("latex", "x"), ("math", "  "), ("text", ""), ("text", "a", float("inf")),
                     ("text", "a", -1), ("text", "a", "1"), ("text", "a", 1, ("b", "c"))):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                Part(*args)

    def test_rows_are_nonempty_and_immutable(self):
        with self.assertRaises(ValidationError):
            Row(())
        row = Row((Part("text", "ABC"),))
        with self.assertRaises(FrozenInstanceError):
            row.parts[0].text = "CD"
        with self.assertRaises(ValidationError):
            replace(row, parts=())

    def test_figure_geometry_is_validated_without_the_parser(self):
        self.assertEqual(Figure("F", "B", side="full").width_pct, 100)
        self.assertEqual(Figure("F", "B", min_height_mm=0).width_pct, 33)
        for kwargs in (dict(side="full", width_pct=33), dict(side="full", min_height_mm=0),
                       dict(side="center"), dict(after="text"), dict(width_pct=81), dict(width_pct=4),
                       dict(min_height_mm=-1), dict(height_mm=0), dict(height_mm=float("nan"))):
            with self.subTest(options=kwargs), self.assertRaises(ValidationError):
                Figure("F", "B", **kwargs)

    def test_fixed_scale_is_a_pair_of_bounded_numbers(self):
        for args in ((1.0,), (0.75, 1), (1, 0.65), (float("nan"), 1), (1, 1.01)):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                LayoutScale(*args)


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.row = Row((Part("text", "Условие"),))
        self.block = Block("B", "setup", (self.row,))

    def test_incomplete_or_inconsistent_blocks_are_rejected(self):
        for kwargs in (dict(rows=()), dict(role="unknown"), dict(role="figure"),
                       dict(figure=Figure("F", "other", after="block_start")),
                       dict(figure=Figure("F", "B")), dict(rows=(self.row, replace(self.row, number=True)))):
            with self.subTest(options=kwargs), self.assertRaises(ValidationError):
                replace(self.block, **kwargs)

    def test_ids_are_unique_on_one_page_only(self):
        block = replace(self.block, figure=Figure("F", "B", after="block_start"))
        other = replace(block, id="C", figure=replace(block.figure, anchor="C"))
        with self.assertRaisesRegex(ValidationError, "duplicate block"):
            Page(blocks=(block, block))
        with self.assertRaisesRegex(ValidationError, "duplicate figure"):
            Page(blocks=(block, other))
        doc = Document(pages=(Page(id="01", blocks=(block,)), Page(id="02", blocks=(block,))))
        self.assertEqual(Document.model_validate_json(doc.model_dump_json()), doc)

    def test_documents_and_pages_cannot_be_empty_or_mix_syntax(self):
        with self.assertRaises(ValidationError):
            Document(pages=())
        with self.assertRaises(ValidationError):
            Page(blocks=())
        with self.assertRaises(ValidationError):
            Page(blocks=(self.block, LegacyText("body", (self.row,))))
        with self.assertRaises(ValidationError):
            Page(blocks=(self.block,), format="A3")

    def test_legacy_diagram_markers_must_balance(self):
        start, end = DiagramStart(20), DiagramEnd()
        for blocks in ((start,), (end,), (start, start, end, end)):
            with self.subTest(blocks=blocks), self.assertRaises(ValidationError):
                LegacyPage(blocks=blocks)
        legacy = LegacyPage(blocks=(start, LegacyText("body", (self.row,)), end))
        self.assertEqual(list(Document(pages=(legacy,)).parts()), list(self.row.parts))

    def test_ink_order_and_variant_counts_include_alternative_formula_breaks(self):
        row = Row((Part("math", "a=b", continuation=("a", "=b")), Part("text", "a"), Part("math", "a")))
        block = replace(self.block, rows=(row, row) + (self.row,) * 5)
        doc = Document(pages=(Page(blocks=(block,)),))
        self.assertEqual(list(doc.ink_requests().items()), [
            (("math", "a=b"), 2), (("math", "a"), 2), (("math", "=b"), 1),
            (("text", "a"), 2), (("text", "Условие"), 4),
        ])

    def test_pdf_plan_matches_reparsed_published_pages(self):
        sections = [Section(f"B{i}", "calculation", lines=["word"]) for i in range(2)]
        source = parse_marked_page(markup(1, sections, []), "draft")
        cache = InkCache(items={"text": {"word": [{"width": 30, "height": 18, "baseline": 12}]}})
        plan = paginate(source.blocks, cache, 42, 6, page_count=2)
        with TemporaryDirectory() as work:
            for number, section in enumerate(sections, 1):
                Path(work, f"page_{number:02}.txt").write_text(markup(number, [section], []), encoding="utf-8")
            self.assertEqual(parse_sources(work), plan.document)

    def test_invalid_figure_reports_its_declaration_without_validation_trace(self):
        for option in ("side=full width_pct=33", "width_pct=nan", "after=unknown", "after=task_number"):
            source = (f"// @page id=P format=A4\n// @figure id=F anchor=B {option}\n"
                      "// @block id=B role=setup\nУсловие\n// @endblock")
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "^page.txt:2: ") as caught:
                parse_marked_page(source, "page.txt")
            self.assertNotIn("validation error", str(caught.exception))
