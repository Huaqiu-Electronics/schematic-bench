"""Standalone CLI, independent of model credentials and generation workflows."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import typer

from .runner import EvaluationConfig, evaluate


app = typer.Typer(no_args_is_help=True, help="KiCad 10.0.7 CLI with 10.0-series inputs; direct exports only, no upgrade or resave.")
DEFAULT_CLI = Path(os.environ.get("KICAD_CLI", shutil.which("kicad-cli") or r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"))


@app.command("evaluate")
def evaluate_command(
    candidate: Path = typer.Option(..., "--candidate", help="Reconstructed .kicad_sch; accepts generator_version 10.0 or 10.0.x."),
    reference: Path = typer.Option(..., "--reference", help="Ground-truth .kicad_sch; accepts generator_version 10.0 or 10.0.x."),
    out: Path = typer.Option(..., "--out", file_okay=False),
    kicad_cli: Path = typer.Option(DEFAULT_CLI, "--kicad-cli"),
    source_image: Path | None = typer.Option(None, "--source-image", exists=True, help="Optional context image; not used in two-CAD scoring."),
    config: Path | None = typer.Option(None, "--config", exists=True, help="JSON threshold configuration. The KiCad version cannot be overridden."),
    allow_missing_candidate_version: bool = typer.Option(False, "--allow-missing-candidate-version", help="Explicitly allow absent candidate generator_version; reference and CLI gates remain strict. No CAD rewriting."),
):
    thresholds = EvaluationConfig(**json.loads(config.read_text(encoding="utf-8"))) if config else EvaluationConfig()
    report = evaluate(candidate, reference, out, kicad_cli, source_image=source_image, config=thresholds,allow_missing_candidate_version=allow_missing_candidate_version)
    typer.echo(json.dumps({"status": report["status"], "passed": report["passed"], "diagnostic_score": report["diagnostic_score"], "report_html": str(out.resolve() / "report.html"), "report_json": str(out.resolve() / "report.json")}, ensure_ascii=False, indent=2))
    raise typer.Exit(0 if report["passed"] else 1 if report["status"] == "fail" or report["status"] == "invalid_candidate" else 2)


@app.command("self-test")
def self_test_command(
    sample: Path = typer.Option(..., "--sample", exists=True),
    out: Path = typer.Option(..., "--out", file_okay=False),
    kicad_cli: Path = typer.Option(DEFAULT_CLI, "--kicad-cli"),
    source_image: Path | None = typer.Option(None, "--source-image", exists=True),
):
    """Verify positive controls, injected faults, and semantic-only rejection."""
    from .selftest import run_self_test
    summary = run_self_test(sample, out, kicad_cli, source_image)
    typer.echo(json.dumps({"passed": summary["passed"], "cases": summary["cases"], "expectations_met": summary["expectations_met"], "summary": str(out.resolve() / "selftest-summary.md")}, ensure_ascii=False, indent=2))
    raise typer.Exit(0 if summary["passed"] else 1)


@app.command("batch")
def batch_command(
    candidates: Path = typer.Option(..., '--candidates', exists=True, file_okay=False),
    references: Path = typer.Option(..., '--references', exists=True, file_okay=False),
    out: Path = typer.Option(..., '--out', file_okay=False),
    kicad_cli: Path = typer.Option(DEFAULT_CLI, '--kicad-cli'),
    workers: int = typer.Option(2, '--workers', min=1, max=4),
    config: Path | None = typer.Option(None, '--config', exists=True),
):
    """Evaluate every .kicad_sch recursively with exact same-name references."""
    from .batch import evaluate_directory
    settings = EvaluationConfig(**json.loads(config.read_text(encoding='utf8'))) if config else EvaluationConfig()
    summary = evaluate_directory(candidates, references, out, kicad_cli, config=settings, workers=workers)
    typer.echo(json.dumps({k: summary[k] for k in ('total', 'completed', 'passed', 'failed', 'errors')}, ensure_ascii=False))
    raise typer.Exit(2 if summary['errors'] else 1 if summary['failed'] else 0)


if __name__ == "__main__":
    app()
