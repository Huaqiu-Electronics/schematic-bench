"""Behavioral checks for denominator integrity and incomplete-review handling."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from schematic_bench.generation import score_report as scorer


def fixture():
    mask = {
        "rubric_version": scorer.VERSION,
        "task_id": "synthetic-review-check",
        "criteria": {i: {"applicable": True, "reason": "Synthetic task includes this structure"}
                     for i in scorer.IDS},
    }
    report = {
        "rubric_version": scorer.VERSION,
        "task_id": mask["task_id"],
        "review_status": "completed",
        "reviewer": {"model": "synthetic-test", "settings": {}},
        "inputs": ["synthetic-sheet.png"],
        "limitations": [],
        "hard_checks": {},
        "criteria": {
            i: {"score": 3, "location": ["Synthetic sheet, region A"],
                "evidence": "A visible relationship is clear.",
                "impact": "The relationship is easy to inspect.", "suggestion": None}
            for i in scorer.IDS
        },
    }
    return report, mask


class ScoringTests(unittest.TestCase):
    def test_perfect_and_zero_scores(self):
        report, mask = fixture()
        self.assertEqual(scorer.validate_and_score(report, mask)["summary"]["score_100"], 100)
        for item in report["criteria"].values():
            item.update(score=0, suggestion="Reorganize this relationship.")
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertEqual(summary["score_100"], 0)
        self.assertEqual(summary["zero_score_ids"], list(scorer.IDS))

    def test_na_uses_fixed_denominator(self):
        report, mask = fixture()
        for i in ("4", "17"):
            mask["criteria"][i] = {"applicable": False, "reason": "Absent from target task"}
            report["criteria"][i]["score"] = "N/A"
        report["criteria"]["1"].update(score=0, suggestion="Group related symbols.")
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertEqual(summary["raw_score"], 21)
        self.assertEqual(summary["max_score"], 24)
        self.assertEqual(summary["score_100"], 87.5)

    def test_candidate_cannot_drop_a_weak_criterion(self):
        report, mask = fixture()
        report["criteria"]["4"]["score"] = "N/A"
        with self.assertRaises(scorer.ValidationError):
            scorer.validate_and_score(report, mask)

    def test_all_na_is_not_perfect(self):
        report, mask = fixture()
        for i in scorer.IDS:
            mask["criteria"][i]["applicable"] = False
            report["criteria"][i]["score"] = "N/A"
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertIsNone(summary["score_100"])
        self.assertFalse(summary["formal_score_available"])

    def test_partial_and_evaluator_failure_never_publish_score(self):
        for status in ("incomplete", "evaluator_error"):
            with self.subTest(status=status):
                report, mask = fixture()
                report.update(review_status=status, limitations=["View unavailable"])
                report["criteria"]["19"]["score"] = None
                summary = scorer.validate_and_score(report, mask)["summary"]
                self.assertEqual(summary["scored_count"], 9)
                self.assertIsNone(summary["score_100"])

    def test_pending_applicability_is_not_na(self):
        report, mask = fixture()
        report.update(review_status="incomplete", limitations=["Target feedback definition missing"])
        mask["criteria"]["4"]["applicable"] = None
        report["criteria"]["4"]["score"] = None
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertEqual(summary["pending_applicability_count"], 1)
        self.assertIsNone(summary["max_score"])
        report["criteria"]["4"]["score"] = "N/A"
        with self.assertRaises(scorer.ValidationError):
            scorer.validate_and_score(report, mask)

    def test_noninteger_and_out_of_range_scores_are_rejected(self):
        for score in (True, False, 2.0, "2", -1, 4, [], {}):
            with self.subTest(score=score):
                report, mask = fixture()
                report["criteria"]["1"]["score"] = score
                with self.assertRaises(scorer.ValidationError):
                    scorer.validate_and_score(report, mask)

    def test_missing_extra_or_mismatched_criteria_are_rejected(self):
        for mutation in ("missing", "extra", "task"):
            report, mask = fixture()
            if mutation == "missing":
                del report["criteria"]["19"]
            elif mutation == "extra":
                report["criteria"]["7"] = copy.deepcopy(report["criteria"]["6"])
            else:
                report["task_id"] = "different-task"
            with self.assertRaises(scorer.ValidationError):
                scorer.validate_and_score(report, mask)

    def test_low_score_requires_evidence_location_and_action(self):
        for field, value in (("evidence", ""), ("location", []), ("suggestion", None)):
            report, mask = fixture()
            report["criteria"]["1"].update(score=1, suggestion="Group related symbols.")
            report["criteria"]["1"][field] = value
            with self.assertRaises(scorer.ValidationError):
                scorer.validate_and_score(report, mask)

    def test_aggregate_is_recomputed_without_mutating_input(self):
        report, mask = fixture()
        report["summary"] = {"score_100": -100}
        result = scorer.validate_and_score(report, mask)
        self.assertEqual(result["summary"]["score_100"], 100)
        self.assertEqual(report["summary"]["score_100"], -100)

    def test_hard_failure_is_separate_from_readability(self):
        report, mask = fixture()
        report["hard_checks"]["connectivity"] = {"status": "failed", "source": "check.json"}
        result = scorer.validate_and_score(report, mask)
        self.assertEqual(result["summary"]["score_100"], 100)
        self.assertEqual(result["summary"]["overall_status"], "incomplete")
        self.assertEqual(result["hard_checks"]["connectivity"]["status"], "failed")
        report["hard_checks"]["connectivity"]["source"] = None
        with self.assertRaises(scorer.ValidationError):
            scorer.validate_and_score(report, mask)

    def test_each_mandatory_failure_determines_overall_status(self):
        for failed in scorer.HARD_CHECK_IDS:
            with self.subTest(failed=failed):
                report, mask = fixture()
                report["hard_checks"][failed] = {"status": "failed", "source": "hard-checks.json"}
                result = scorer.validate_and_score(report, mask)
                self.assertEqual(result["summary"]["overall_status"], "failed")
                self.assertEqual(result["summary"]["failed_hard_check_ids"], [failed])
                self.assertEqual(len(result["summary"]["pending_hard_check_ids"]), 3)
                self.assertEqual(result["summary"]["score_100"], 100)

    def test_passing_hard_checks_are_independent_of_qualitative_judgment(self):
        report, mask = fixture()
        for item in report["criteria"].values():
            item.update(score=0, suggestion="Reorganize this relationship.")
        report["hard_checks"] = {
            name: {"status": "passed", "source": "hard-checks.json"} for name in scorer.HARD_CHECK_IDS
        }
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertEqual(summary["score_100"], 0)
        self.assertEqual(summary["overall_status"], "passed")
        first_check = scorer.HARD_CHECK_IDS[0]
        report["hard_checks"][first_check] = {"status": "unknown", "source": None}
        summary = scorer.validate_and_score(report, mask)["summary"]
        self.assertEqual(summary["overall_status"], "incomplete")
        self.assertEqual(summary["pending_hard_check_ids"], [first_check])

    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"criteria":{"1":{},"1":{}}}', encoding="utf-8")
            with self.assertRaises(scorer.ValidationError):
                scorer.read_json(path)

    def test_cli_round_trip_and_input_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report, mask = fixture()
            report_path, mask_path, output = root / "review.json", root / "mask.json", root / "verified.json"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            mask_path.write_text(json.dumps(mask), encoding="utf-8")
            command = [sys.executable, "-B", "-X", "utf8", "-m", "schematic_bench.generation.score_report", str(report_path),
                       "--applicability", str(mask_path), "--output", str(output)]
            completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(scorer.read_json(output)["summary"]["score_100"], 100)
            check_path = root / "hard-checks.json"
            checks = {name: {"status": "passed", "source": str(check_path)} for name in scorer.HARD_CHECK_IDS}
            check_path.write_text(json.dumps(checks), encoding="utf-8")
            imported = subprocess.run(command + ["--hard-checks", str(check_path)], capture_output=True,
                                      text=True, encoding="utf-8")
            self.assertEqual(imported.returncode, 0, imported.stderr)
            self.assertEqual(scorer.read_json(output)["summary"]["overall_status"], "passed")
            command[-1] = str(report_path)
            rejected = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(rejected.returncode, 2)
            self.assertEqual(scorer.read_json(report_path), report)


if __name__ == "__main__":
    unittest.main()
