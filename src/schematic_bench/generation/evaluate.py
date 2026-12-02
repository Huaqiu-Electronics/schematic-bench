"""Write generation reports and batch summaries around the existing checks."""

import csv
import hashlib
from html import escape
import json
from pathlib import Path
from urllib.parse import quote

from ..runtime import version, write_json
from .check_schematic import run_checks
from .kicad_sexpr import page_contents
from .score_report import HARD_CHECK_IDS, read_json, validate_and_score


def write_html(path: Path, title: str, content: str) -> None:
    path.write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(title)}</title><style>'
        'body{font:16px system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:66rem}'
        'table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ddd;'
        'text-align:left;padding:.55rem}pre{white-space:pre-wrap;overflow-wrap:anywhere}'
        'summary{cursor:pointer}a{color:#0645ad}</style>'
        f'<h1>{escape(title)}</h1>{content}</html>\n', encoding="utf-8"
    )


def evaluate(candidate: Path, reference: Path | None, out: Path, cli: str,
             *, review: Path | None = None, applicability: Path | None = None,
             cli_version: str | None = None) -> dict:
    if (review is None) != (applicability is None):
        raise ValueError("Provide both --review and --applicability to import a review.")
    candidate = candidate.resolve()
    reference = reference.resolve() if reference else None
    if any(path.suffix.casefold() != ".kicad_sch" for path in (candidate, reference) if path):
        raise ValueError("Inputs must be KiCad .kicad_sch files.")
    if review:
        report = read_json(review)
        mask = read_json(applicability)
    hashes = {}
    for role, path in (("candidate", candidate), ("reference", reference)):
        if path and path.is_file():
            with path.open("rb") as handle:
                hashes[role] = hashlib.file_digest(handle, "sha256").hexdigest()
    cli_version = cli_version or version(cli, "version")
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    check_path = out / "hard-checks.json"
    checks = run_checks(candidate, reference, cli, check_path)
    write_json(check_path, checks)
    states = {item["status"] for item in checks.values()}
    overall = "failed" if "failed" in states else "passed" if states == {"passed"} else "incomplete"
    result = {"schema_version": 1, "track": "generation", "overall_status": overall,
              "candidate": str(candidate), "reference": str(reference) if reference else None,
              "input_sha256": hashes, "kicad_cli_version": cli_version, "hard_checks": checks,
              "review_status": "not_run", "readability_score_100": None}
    if review:
        verified = validate_and_score({**report, "hard_checks": checks}, mask)
        write_json(out / "verified-review.json", verified)
        result.update(review_status=verified["review_status"],
                      readability_score_100=verified["summary"]["score_100"])
    write_json(out / "report.json", result)
    score = result["readability_score_100"]
    score_label = f"{score:.2f} / 100" if score is not None else escape(result["review_status"])
    rows = []
    for name, check in checks.items():
        evidence = escape(json.dumps(check, ensure_ascii=False, indent=2))
        rows.append(f'<tr><th scope="row">{escape(name.replace("_", " "))}</th><td>{escape(check["status"])}</td>'
                    f'<td><details><summary>Details</summary><pre>{evidence}</pre></details></td></tr>')
    links = '<a href="report.json">JSON report</a>'
    if review:
        links += ' · <a href="verified-review.json">Verified readability review</a>'
    write_html(out / "report.html", f"Generation evaluation · {candidate.name}",
               f'<p>Task result <strong>{overall}</strong> · Readability {score_label}</p><p>{links}</p>'
               '<table><thead><tr><th>Check</th><th>Status</th><th>Evidence</th></tr></thead>'
               f'<tbody>{"".join(rows)}</tbody></table>')
    return result


def batch(candidates: Path, references: Path, out: Path, cli: str) -> dict:
    candidates = candidates.resolve()
    paths = sorted(candidates.glob("*.kicad_sch"))
    paths += sorted(path for group in candidates.iterdir() if group.is_dir()
                    for path in group.glob("*.kicad_sch"))
    children = {sheet for path in paths for sheet, _, _ in page_contents(path, path.parent, set()) if sheet != path}
    paths = [path for path in paths if path not in children]
    if not paths:
        raise ValueError("No candidate .kicad_sch files found.")
    cli_version = version(cli, "version")
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for path in paths:
        relative = path.relative_to(candidates)
        report_dir = relative.with_suffix("") if relative.parent != Path(".") else Path("root") / relative.stem
        result = evaluate(path, references / path.name, out / report_dir, cli, cli_version=cli_version)
        rows.append({"candidate": relative.as_posix(), "overall_status": result["overall_status"],
                     **{name: result["hard_checks"][name]["status"] for name in HARD_CHECK_IDS},
                     "report": (report_dir / "report.json").as_posix(),
                     "report_html": (report_dir / "report.html").as_posix()})
    counts = {state: sum(row["overall_status"] == state for row in rows)
              for state in ("passed", "failed", "incomplete")}
    summary = {"total": len(rows), "kicad_cli_version": cli_version, **counts, "results": rows}
    write_json(out / "summary.json", summary)
    with (out / "summary.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    links = [f'<tr><td><a href="{escape(quote(row["report_html"]))}">{escape(row["candidate"])}</a></td>'
             f'<td>{row["overall_status"]}</td></tr>' for row in rows]
    write_html(out / "summary.html", "Generation batch",
               f'<p>{counts["passed"]} passed · {counts["failed"]} failed · {counts["incomplete"]} incomplete</p>'
               '<p><a href="summary.json">JSON summary</a> · <a href="summary.csv">CSV summary</a></p>'
               '<table><thead><tr><th>Candidate</th><th>Status</th></tr></thead>'
               f'<tbody>{"".join(links)}</tbody></table>')
    return summary
