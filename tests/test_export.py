import json
import sys
import unittest
from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


@unittest.skipUnless(
    find_spec("pymupdf") and find_spec("PIL"),
    "requires PDF export dependencies",
)
class ExportTests(unittest.TestCase):
    def test_check_only_writes_report_and_finishes_without_rendering(self):
        from scrawler_mcp.render.export import main

        with TemporaryDirectory() as directory:
            job = Path(directory)
            work = job / "work"
            work.mkdir()
            source = work / "pages.md"
            source.write_text("word\n", encoding="utf-8")
            cache = {
                "items": {
                    "text": {
                        "word": [{"width": 30, "height": 18, "baseline": 12}]
                    }
                }
            }
            (work / "ink-cache.json").write_text(
                json.dumps(cache), encoding="utf-8"
            )

            stdout = StringIO()
            with patch.object(
                sys,
                "argv",
                [
                    "export.py",
                    str(source),
                    "--check-only",
                    "--check-seeds",
                    "1",
                ],
            ):
                with redirect_stdout(stdout):
                    main()

            report = json.loads(
                (work / "layout-check.json").read_text(encoding="utf-8")
            )
            self.assertEqual(report["checked_seeds"], [42, 43])
            self.assertEqual(len(report["pages"]), 1)
            self.assertIn(
                "1 A4 pages. Geometry checked for seeds [42, 43].",
                stdout.getvalue(),
            )
            self.assertFalse((job / "output").exists())
            self.assertFalse((work / "render-42").exists())

    def test_verify_exports_accepts_a_figure_shorter_than_one_pixel(self):
        from scrawler_mcp.render.export import draw, verify_exports
        from scrawler_mcp.render.layout import layout
        from scrawler_mcp.domain.ink import InkCache
        from scrawler_mcp.domain.content import Figure
        from scrawler_mcp.domain.document import Block, Document, Page

        figure = Figure(
            "F1",
            "B1",
            after="block_start",
            side="full",
            width_pct=100,
            height_mm=0.01,
        )
        block = Block(id="B1", role="figure", figure=figure)
        pages, _ = layout(
            Document(pages=(Page(blocks=(block,)),)),
            InkCache(items={}),
            seed=42,
            margin=6,
        )

        with TemporaryDirectory() as directory:
            stage = Path(directory)
            draw(pages, stage)
            verify_exports(stage, pages)
