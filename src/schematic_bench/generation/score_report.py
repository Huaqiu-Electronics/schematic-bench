#!/usr/bin/env python3
"""Validate a readability review against a fixed task mask and recompute its summary."""

import argparse
import json
import sys
from pathlib import Path

VERSION = "schematic-readability-v1.0"
IDS = ("1", "2", "3", "4", "5", "6", "8", "17", "18", "19")
HARD_CHECK_IDS = (
    "netlist_equivalence", "no_wire_through_symbols", "no_symbol_overlap", "symbols_within_sheet",
)


class ValidationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValidationError(f"Non-finite JSON number: {value}")


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
    )


def validate_and_score(report, applicability):
    for name, document in (("report", report), ("applicability", applicability)):
        require(isinstance(document, dict), f"{name} must be an object")
        require(document.get("rubric_version") == VERSION, f"{name}: wrong rubric_version")
        require(nonempty(document.get("task_id")), f"{name}: task_id is required")
        criteria = document.get("criteria")
        require(isinstance(criteria, dict), f"{name}: criteria must be an object")
        require(set(criteria) == set(IDS), f"{name}: criteria must contain exactly {', '.join(IDS)}")
    require(report["task_id"] == applicability["task_id"], "task_id mismatch")
    status = report.get("review_status")
    require(status in ("completed", "incomplete", "evaluator_error"), "Invalid review_status")
    reviewer = report.get("reviewer")
    require(isinstance(reviewer, dict) and nonempty(reviewer.get("model")), "reviewer.model is required")
    require(isinstance(reviewer.get("settings"), dict), "reviewer.settings must be an object")
    inputs = report.get("inputs")
    require(isinstance(inputs, list) and bool(inputs) and all(nonempty(x) for x in inputs),
            "inputs must list actual input identifiers")
    limitations = report.get("limitations")
    require(isinstance(limitations, list) and all(nonempty(x) for x in limitations),
            "limitations must be a list of nonempty strings")
    if status != "completed":
        require(bool(limitations), "Non-completed reviews must explain limitations")
    checks = report.get("hard_checks")
    require(isinstance(checks, dict), "hard_checks must be an object")
    checks = dict(checks)
    for name in HARD_CHECK_IDS:
        checks.setdefault(name, {"status": "not_run", "source": None})
    for name, check in checks.items():
        require(nonempty(name) and isinstance(check, dict), "Invalid hard_checks entry")
        require(check.get("status") in ("passed", "failed", "not_run", "unknown"),
                f"hard_checks.{name}: invalid status")
        source = check.get("source")
        require(source is None or nonempty(source), f"hard_checks.{name}: invalid source")
        if check["status"] in ("passed", "failed"):
            require(nonempty(source), f"hard_checks.{name}: evidence source is required")

    failed_checks = [name for name in HARD_CHECK_IDS if checks[name]["status"] == "failed"]
    pending_checks = [name for name in HARD_CHECK_IDS if checks[name]["status"] in ("not_run", "unknown")]
    overall_status = "failed" if failed_checks else "incomplete" if pending_checks else "passed"

    applicable_count = not_applicable_count = pending_count = 0
    scores = {}
    for criterion_id in IDS:
        mask = applicability["criteria"][criterion_id]
        item = report["criteria"][criterion_id]
        require(isinstance(mask, dict), f"Mask {criterion_id}: must be an object")
        active = mask.get("applicable")
        require("applicable" in mask and (active is None or type(active) is bool),
                f"Mask {criterion_id}: applicable must be true, false or null")
        require(nonempty(mask.get("reason")), f"Mask {criterion_id}: reason is required")
        require(isinstance(item, dict) and "score" in item, f"Criterion {criterion_id}: score is required")
        score = item["score"]
        locations = item.get("location")
        require(isinstance(locations, list) and all(nonempty(x) for x in locations),
                f"Criterion {criterion_id}: location must be a list of strings")
        require(nonempty(item.get("evidence")), f"Criterion {criterion_id}: evidence is required")
        require(nonempty(item.get("impact")), f"Criterion {criterion_id}: impact is required")
        suggestion = item.get("suggestion")
        require(suggestion is None or nonempty(suggestion), f"Criterion {criterion_id}: invalid suggestion")

        if active is False:
            not_applicable_count += 1
            require(score == "N/A", f"Criterion {criterion_id}: fixed mask requires N/A")
        elif active is None:
            pending_count += 1
            require(score is None, f"Criterion {criterion_id}: pending applicability requires null")
            require(status != "completed", "Completed review cannot have pending applicability")
        else:
            applicable_count += 1
            if score is None:
                require(status != "completed", f"Criterion {criterion_id}: completed review needs an integer score")
                continue
            require(type(score) is int and 0 <= score <= 3,
                    f"Criterion {criterion_id}: applicable score must be an integer 0..3, not N/A")
            require(bool(locations), f"Criterion {criterion_id}: scored items need a location")
            if score < 3:
                require(nonempty(suggestion), f"Criterion {criterion_id}: score 0..2 needs a suggestion")
            scores[criterion_id] = score

    publish = status == "completed" and pending_count == 0 and applicable_count > 0
    minimum = min(scores.values()) if scores else None
    raw = sum(scores.values()) if publish else None
    summary = {
        "overall_status": overall_status,
        "failed_hard_check_ids": failed_checks,
        "pending_hard_check_ids": pending_checks,
        "applicable_count": applicable_count,
        "not_applicable_count": not_applicable_count,
        "pending_applicability_count": pending_count,
        "scored_count": len(scores),
        "raw_score": raw,
        "max_score": 3 * applicable_count if pending_count == 0 else None,
        "mean_score_0_3": raw / applicable_count if publish else None,
        "score_100": 100 * raw / (3 * applicable_count) if publish else None,
        "minimum_score": minimum if publish else None,
        "zero_score_ids": [i for i in IDS if scores.get(i) == 0],
        "lowest_score_ids": [i for i in IDS if i in scores and scores[i] == minimum] if publish else [],
        "formal_score_available": publish,
    }
    return {**report, "hard_checks": checks, "summary": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--applicability", type=Path, required=True)
    parser.add_argument("--hard-checks", type=Path, help="Read the four mandatory checks from hard-checks.json")
    parser.add_argument("--output", type=Path, help="Write a new verified report; default: stdout")
    args = parser.parse_args()
    try:
        if args.output:
            inputs = (args.report, args.applicability, args.hard_checks)
            require(all(args.output.resolve() != path.resolve() for path in inputs if path),
                    "Output must not overwrite an input")
        report = read_json(args.report)
        if args.hard_checks:
            require(isinstance(report, dict) and isinstance(report.get("hard_checks"), dict),
                    "report.hard_checks must be an object")
            measured = read_json(args.hard_checks)
            require(isinstance(measured, dict) and set(measured) == set(HARD_CHECK_IDS),
                    "Hard-check input must contain exactly the four mandatory checks")
            report["hard_checks"] = {**report["hard_checks"], **measured}
        result = validate_and_score(report, read_json(args.applicability))
        payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding="utf-8")
            print(f"Validated report: {args.output}")
        else:
            print(payload, end="")
    except (OSError, ValueError) as exc:
        print(f"Validation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
