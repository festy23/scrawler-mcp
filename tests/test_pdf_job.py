"""Check PDF settings and the version 1 resume format."""

import json
import unittest

from pydantic import ValidationError

from scrawler_mcp.pdf.job import PdfJob, PdfOptions


class PdfJobTests(unittest.TestCase):
    """Cover both fresh jobs and saved progress."""

    def test_resume_only_changes_supplied_options(self) -> None:
        """Explicit defaults override saved values on resume."""
        options = PdfOptions(seed=123, margin_mm=8, pages=7)
        changes = PdfOptions(seed=42, pages=0)
        self.assertEqual(options.merge(changes), PdfOptions(margin_mm=8))
        self.assertEqual(options.pages, 7)

    def test_existing_job_round_trip(self) -> None:
        """Preserve old optional keys and automatic size selection."""
        saved = {
            "version": 1,
            "input": "notes.pdf",
            "source_sha256": "a" * 64,
            "options": {
                "pages": 0,
                "min_size_factor": None,
                "ocr": "auto",
                "ocr_lang": "rus+eng",
                "seed": 42,
                "margin_mm": 6,
                "check_seeds": 2,
            },
            "runs": [
                {"arguments": ["--input", "notes.pdf"], "prepare_only": True}
            ],
        }
        job = PdfJob.model_validate(saved)
        self.assertEqual(json.loads(job.manifest_json()), saved)

    def test_invalid_saved_settings_fail_before_layout(self) -> None:
        """Reject invalid dimensions, OCR modes and page counts."""
        for overrides in (
            {"pages": -1},
            {"margin_mm": 3},
            {"ocr": "bad"},
            {"check_seeds": 21},
            {"min_size_factor": 0.1},
        ):
            with (
                self.subTest(overrides=overrides),
                self.assertRaises(ValidationError),
            ):
                PdfOptions.model_validate(overrides)
