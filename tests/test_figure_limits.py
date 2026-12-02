import unittest

from paper_limits import compile_limits, evaluate_limits, figure_notes


class FigureLimitsTest(unittest.TestCase):
    def test_panel_gap_and_unmeasurable_panel(self):
        plan = {"targets": [{"id": key, "metric": "accuracy"} for key in ("main", "base")]}
        quote = "Figure 2 shows a gain over baseline."
        rows = [{"target": key, "measure": "metric", "min": 0, "max": 1, "quote": quote}
                for key in ("main", "base")]
        rows.append({"target": "main", "baseline": "base", "measure": "metric_gap", "min": 0.05,
                     "quote": quote, "figure": "result.png", "panel": "2a", "why": "Primary contrast."})
        response = {"limits": rows, "figure_notes": [{"figure": "result.png", "panel": "2b",
                    "priority": "needs_evidence", "reason": "Missing uncertainty estimates."}]}
        rules = compile_limits(response, quote, plan, ["result.png"])
        self.assertEqual(figure_notes(response, ["result.png"], rules), response["figure_notes"])
        with self.assertRaises(ValueError):
            figure_notes(response, ["result.png", "unexamined.png"], rules)
        comparison = {"passed": True, "assertions": {}, "checks": [
            {"id": "main", "candidate_actual": 0.8, "actual": 0.76, "passed": True},
            {"id": "base", "candidate_actual": 0.7, "actual": 0.74, "passed": True}]}
        evaluate_limits(rules, comparison, {}, {}, 1)
        self.assertFalse(comparison["passed"])
        self.assertFalse(comparison["assertions"]["limit:3"]["passed"])
        self.assertEqual(len(comparison["assertions"]), 3)
