import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scrawler_mcp.render.ink import (
    HandFormula,
    fit_integral,
    fit_neural_bar,
    fit_neural_sign,
    fit_radical,
    formula,
    logarithm_glyphs,
    logarithm_shape,
    neural_shape,
)


# Simulated model samples with pen points in their original proportions.
ROOT_PATH = [
    [0, 0.48],
    [0.08, 0.55],
    [0.16, 0.7],
    [0.25, 0.92],
    [0.31, 0.75],
    [0.40, 0.40],
    [0.56, 0.09],
    [0.7, 0.07],
    [0.8, 0.055],
    [0.9, 0.06],
    [1, 0.07],
]
DASH_PATH = [
    [0, 0.03],
    [0.15, 0.02],
    [0.41, 0.04],
    [0.6, 0.05],
    [0.8, 0.01],
    [1, 0.02],
]


class InkShapeTests(unittest.TestCase):
    def test_logarithm_o_rejects_a_single_stroke_with_two_bowls(self):
        angle = np.linspace(0, 2 * np.pi, 30)
        oval = np.column_stack((np.cos(angle), np.sin(angle)))
        double = np.vstack((oval, oval[::-1] + [1.8, 0]))
        np.testing.assert_array_equal(logarithm_shape("o", [oval]), oval)
        self.assertIsNone(logarithm_shape("o", [double]))

    def test_logarithms_keep_case_and_leave_other_mathjax_glyphs_in_place(
        self,
    ):
        tex = r"\frac{Log(z-1)+\log(z+1)}{z^2+1}+\operatorname{Log}^2 z+\frac{Lo}{g}"
        glyphs = formula.layout([tex])[0]["glyphs"]
        groups = list(logarithm_glyphs(glyphs))
        self.assertEqual([word for _, word in groups], ["Log", "log", "Log"])
        writer = HandFormula.__new__(HandFormula)
        path = np.asarray([[0, 0], [0.25, 0.5], [0.50, 1]])
        writer.logarithm_letters = {char: [path] for char in "Llog"}
        writer.screened_letters = {
            "q": []
        }  # nothing screened: the letter goes to the glyph model
        with (
            patch.object(
                formula.FormulaWriter,
                "_own_marks",
                side_effect=lambda glyphs, _: (glyphs, []),
            ),
            patch.object(
                writer,
                "_neural_sign",
                return_value=neural_shape("–", [DASH_PATH]),
            ),
            patch(
                "scrawler_mcp.render.ink.fit_neural_sign",
                wraps=fit_neural_sign,
            ) as fit,
        ):
            ordinary, marks = writer._own_marks(
                glyphs, np.random.default_rng(42)
            )
        replaced = {
            start + offset
            for start, word in groups
            for offset in range(len(word))
        }
        self.assertEqual(
            [call.args[1] for call in fit.call_args_list],
            [glyphs[i]["bbox"] for i in sorted(replaced)],
        )
        self.assertTrue(all(glyphs[i] not in ordinary for i in replaced))
        self.assertTrue(
            all(glyph in ordinary for glyph in glyphs if glyph["c"] == "1D467")
        )
        self.assertGreaterEqual(len(marks), len(replaced))

    def test_complete_formula_uses_scrawler_marks_and_keeps_mathjax_positions(
        self,
    ):
        tex = r"\int_0^2\left[\frac{\sqrt{x(2-x)}}{x+3}\right]dx"
        layout = formula.layout([tex])[0]["glyphs"]
        integral = [
            [0.4, 0.11],
            [0.41, 0.035],
            [0.34, 0],
            [0.28, 0.17],
            [0.25, 0.54],
            [0.19, 0.87],
            [0.12, 1],
            [0.02, 0.98],
            [0, 0.92],
        ]
        bracket = np.asarray([
            [0.26, 0],
            [0.09, 0.01],
            [0.01, 0.06],
            [0, 0.55],
            [0.015, 0.96],
            [0.27, 1],
        ])
        samples = {
            "∫": integral,
            "√": ROOT_PATH,
            "[": bracket,
            "]": bracket * [-1, 1],
            "–": DASH_PATH,
        }
        writer = HandFormula.__new__(HandFormula)
        writer.neural_signs = {
            char: [neural_shape(char, [path])]
            for char, path in samples.items()
        }
        with (
            patch.object(
                formula.FormulaWriter,
                "_own_marks",
                side_effect=lambda glyphs, _: (glyphs, []),
            ),
            patch.object(
                writer, "_neural_sign", wraps=writer._neural_sign
            ) as sample,
            patch.object(
                writer, "_compose_layout", return_value=([], [])
            ) as compose,
        ):
            marks, missing = writer.compose(tex, np.random.default_rng(42))

        self.assertEqual(missing, [])
        self.assertCountEqual(
            [call.args[0] for call in sample.call_args_list], samples.keys()
        )
        self.assertGreaterEqual(len(marks), 6)
        ordinary = compose.call_args.args[0]
        required = {"0", "2", "3", "x", "d"}
        for glyph in layout:
            if formula.class_of(glyph["c"]) in required:
                self.assertIn(glyph, ordinary)
        self.assertTrue(
            required <= {formula.class_of(glyph["c"]) for glyph in ordinary}
        )

    def test_formula_of_drawn_signs_only_keeps_its_strokes(self):
        writer = HandFormula.__new__(HandFormula)
        writer._picker = (
            SimpleNamespace()
        )  # never asked: no symbol goes through the glyph composer
        with patch.object(
            formula.FormulaWriter,
            "_own_marks",
            side_effect=lambda glyphs, rng: (glyphs, []),
        ):
            strokes, missing = writer.compose(
                r"\pm1", np.random.default_rng(42)
            )  # two drawn signs, no model glyph
            self.assertEqual(missing, [])
            self.assertGreaterEqual(len(strokes), 4)
            self.assertEqual(writer.report, {})

    def test_integral_fitting_preserves_shape_and_slot(self):
        path = [
            [0.4, 0.11],
            [0.41, 0.035],
            [0.34, 0],
            [0.28, 0.17],
            [0.25, 0.54],
            [0.19, 0.87],
            [0.12, 1],
            [0.02, 0.98],
            [0, 0.92],
        ]
        box = [55, -1361, 944, 861]
        sample = neural_shape("∫", [path])
        fitted = fit_neural_sign(sample, box)
        normalized = lambda points: (
            (points - points.min(0)) / np.ptp(points, axis=0)
        )
        np.testing.assert_allclose(normalized(fitted), normalized(sample))
        self.assertTrue(
            np.all(fitted.min(0) >= np.array(box[:2]) * formula.LAYOUT_SCALE)
        )
        self.assertTrue(
            np.all(fitted.max(0) <= np.array(box[2:]) * formula.LAYOUT_SCALE)
        )

    def test_upright_integral_leaves_clearance_at_the_lower_limit(self):
        path = np.array([
            [0.4, 0.11],
            [0.41, 0.035],
            [0.34, 0],
            [0.35, 0.17],
            [0.34, 0.54],
            [0.34, 0.84],
            [0.25, 0.97],
            [0.02, 1],
            [0, 0.92],
        ])
        box = [55, -1361, 944, 861]
        limit = {"bbox": [616.6, 425.5, 914.2, 912]}
        fitted = fit_integral(path, box, [limit])
        left, top = np.asarray(limit["bbox"][:2]) * formula.LAYOUT_SCALE
        gap = 0.36 * formula.X_HEIGHT
        near_limit = fitted[fitted[:, 1] >= top - gap, 0]
        self.assertLessEqual(near_limit.max(), left - gap + 1e-10)
        np.testing.assert_array_equal(
            fitted[:, 1], fit_neural_sign(path, box)[:, 1]
        )

    def test_radical_keeps_its_own_stroke_and_excludes_imaginary_radicand(
        self,
    ):
        extra = [
            [0.6, 0.3],
            [0.62, 0.31],
            [0.63, 0.34],
            [0.64, 0.48],
            [0.65, 0.67],
        ]
        shape = neural_shape("√", [extra, ROOT_PATH])
        hook, rail = fit_radical(
            shape, [72, -830.8, 853, 169.2], [853, -830.8, 1425, -770.8]
        )
        np.testing.assert_allclose(hook[-1], rail[0])
        self.assertLess(rail[0, 0], 853 * formula.LAYOUT_SCALE)
        self.assertAlmostEqual(rail[-1, 0], 1425 * formula.LAYOUT_SCALE)
        self.assertEqual(len(hook) + len(rail), len(ROOT_PATH) + 1)
        self.assertGreater(hook[:, 1].max(), hook[0, 1])
        self.assertGreater(hook[0, 1], hook[-1, 1])

    def test_nested_and_indexed_roots_keep_index_and_radicand(self):
        result = formula.layout([r"\sqrt[3]{x\sqrt{y}}"])[0]
        self.assertTrue(result and result["ok"])
        glyphs = result["glyphs"]
        writer = HandFormula.__new__(HandFormula)
        with (
            patch.object(
                formula.FormulaWriter,
                "_own_marks",
                side_effect=lambda glyphs, _: (glyphs, []),
            ),
            patch.object(
                writer,
                "_neural_sign",
                return_value=neural_shape("√", [ROOT_PATH]),
            ),
        ):
            ordinary, marks = writer._own_marks(
                glyphs, np.random.default_rng(42)
            )
        self.assertEqual(len(marks), 4)
        self.assertEqual(
            ordinary, [g for g in glyphs if g["c"] not in ("221A", "BAR")]
        )
        self.assertIn("33", [g["c"] for g in ordinary])

    def test_bracket_requires_both_arms(self):
        opening = [
            [0.26, 0],
            [0.09, 0.01],
            [0.01, 0.06],
            [0, 0.55],
            [0.015, 0.96],
            [0.27, 1],
        ]
        np.testing.assert_array_equal(neural_shape("[", [opening]), opening)
        self.assertIsNone(neural_shape("[", [opening[:-1]]))
        closing = np.asarray(opening) * [-1, 1]
        np.testing.assert_array_equal(neural_shape("]", [closing]), closing)

    def test_fraction_stroke_has_full_width_and_retains_native_unevenness(
        self,
    ):
        dash = neural_shape("–", [DASH_PATH])
        stroke = fit_neural_bar(dash, [0, -50, 1800, 25])
        np.testing.assert_allclose(stroke[[0, -1], 0], (0, 180))
        self.assertTrue(np.all((-5 <= stroke[:, 1]) & (stroke[:, 1] <= 2.5)))
        self.assertGreater(np.ptp(stroke[:, 1]), 0)
        np.testing.assert_allclose(
            (stroke[:, 1] - stroke[:, 1].min()) / np.ptp(stroke[:, 1]),
            (dash[:, 1] - dash[:, 1].min()) / np.ptp(dash[:, 1]),
        )


if __name__ == "__main__":
    unittest.main()
