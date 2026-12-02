"""Command-line entry point for the two benchmark tracks."""

import json
from pathlib import Path
import shutil
import subprocess

import typer

from .generation import evaluate as generation
from .reconstruction.cli import app as reconstruction_app
from .reconstruction.input_version import REQUIRED_KICAD_VERSION
from .runtime import executable, version


app = typer.Typer(no_args_is_help=True, help="Evaluate KiCad schematic generation and image reconstruction.")
generation_app = typer.Typer(no_args_is_help=True, help="Check generated layouts and review readability.")
codex_app = typer.Typer(no_args_is_help=True, help="Run a task with the optional Codex CLI harness.")
app.add_typer(generation_app, name="generation")
app.add_typer(reconstruction_app, name="reconstruction")
app.add_typer(codex_app, name="codex")


def kicad(binary: str | None) -> str:
    return executable(binary, "kicad-cli", "KICAD_CLI")


def echo_result(data: dict) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


def error(exc: Exception) -> None:
    typer.echo(str(exc), err=True)
    raise typer.Exit(2)


@app.command()
def doctor(kicad_cli: str | None = typer.Option(None), require_codex: bool = typer.Option(False)):
    """Print installed tool versions and verify the reference KiCad version."""
    try:
        cli = kicad(kicad_cli)
        installed = version(cli, "version")
        codex = executable(None, "codex", "CODEX_CLI") if require_codex else shutil.which("codex")
        echo_result({"kicad_cli": cli, "kicad_version": installed, "reconstruction_required": REQUIRED_KICAD_VERSION,
                     "codex_version": version(codex, "--version") if codex else None})
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error(exc)
    raise typer.Exit(0 if installed == REQUIRED_KICAD_VERSION else 2)


@app.command("prepare-data")
def prepare_data(manifest: Path = typer.Option(Path("cases/manifest.json"), exists=True, dir_okay=False),
                 out: Path = typer.Option(..., file_okay=False),
                 local_references: Path | None = typer.Option(None, exists=True, file_okay=False),
                 generation_inputs: bool = typer.Option(False),
                 case_id: list[str] | None = typer.Option(None, "--case", help="Repeat to prepare specific case IDs."),
                 kicad_cli: str | None = typer.Option(None)):
    """Prepare matched reference CAD and PNGs and optionally extract generation inputs."""
    from urllib.error import URLError
    from .data import prepare

    try:
        report = prepare(manifest, out, kicad(kicad_cli), local=local_references,
                         questions=generation_inputs, case_ids=tuple(case_id or ()))
    except (AssertionError, KeyError, OSError, ValueError, URLError, subprocess.TimeoutExpired) as exc:
        error(exc)
    echo_result({"cases": len(report["cases"]), "mode": report["mode"], "out": str(out)})


@generation_app.command("evaluate")
def evaluate_generation(candidate: Path = typer.Option(..., exists=True, dir_okay=False),
                        reference: Path | None = typer.Option(None, exists=True, dir_okay=False),
                        out: Path = typer.Option(..., file_okay=False),
                        kicad_cli: str | None = typer.Option(None),
                        review: Path | None = typer.Option(None, exists=True, dir_okay=False),
                        applicability: Path | None = typer.Option(None, exists=True, dir_okay=False)):
    """Run four hard checks and optionally import a readability review."""
    try:
        report = generation.evaluate(candidate, reference, out, kicad(kicad_cli),
                                     review=review, applicability=applicability)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error(exc)
    echo_result({key: report[key] for key in ("overall_status", "review_status", "readability_score_100")})
    raise typer.Exit({"passed": 0, "failed": 1, "incomplete": 2}[report["overall_status"]])


@generation_app.command("batch")
def batch_generation(candidates: Path = typer.Option(..., exists=True, file_okay=False),
                     references: Path = typer.Option(..., exists=True, file_okay=False),
                     out: Path = typer.Option(..., file_okay=False),
                     kicad_cli: str | None = typer.Option(None)):
    """Check root-level candidates grouped in flat directories."""
    try:
        report = generation.batch(candidates, references, out.resolve(), kicad(kicad_cli))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error(exc)
    echo_result({key: report[key] for key in ("total", "passed", "failed", "incomplete")})
    raise typer.Exit(2 if report["incomplete"] else 1 if report["failed"] else 0)


@generation_app.command("review")
def review_generation(candidate: Path = typer.Option(..., exists=True, dir_okay=False),
                      applicability: Path = typer.Option(..., exists=True, dir_okay=False),
                      out: Path = typer.Option(..., file_okay=False),
                      model: str = typer.Option(..., help="Exact model ID at the selected backend."),
                      backend: str = typer.Option("codex", help="codex or anthropic"),
                      effort: str = typer.Option("medium", help="Codex reasoning effort."),
                      kicad_cli: str | None = typer.Option(None),
                      codex_cli: str | None = typer.Option(None),
                      profile: str | None = typer.Option(None, help="Optional Codex CLI profile."),
                      env_file: Path | None = typer.Option(None, exists=True, dir_okay=False),
                      context: Path | None = typer.Option(None, exists=True, dir_okay=False),
                      timeout: int = typer.Option(300, min=1)):
    """Render a candidate and obtain evidence for the ten readability criteria."""
    from .generation.review import review

    if backend not in {"codex", "anthropic"}:
        raise typer.BadParameter("Choose codex or anthropic.", param_hint="--backend")
    if env_file and backend != "anthropic":
        raise typer.BadParameter("Use --env-file with the anthropic backend.", param_hint="--env-file")
    try:
        report = review(candidate, applicability, out, kicad(kicad_cli), model=model,
                        backend=backend, effort=effort, codex_cli=codex_cli, profile=profile,
                        env_file=env_file, context=context, timeout=timeout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error(exc)
    echo_result({"review_status": report["review_status"], "score_100": report["summary"]["score_100"],
                 "limitations": report["limitations"], "report": str(out / "review.json")})
    raise typer.Exit(0 if report["review_status"] == "completed" else 2)


@codex_app.command("run")
def codex_candidate(track: str = typer.Option(..., help="generation or reconstruction"),
                    source: Path = typer.Option(..., "--input", exists=True),
                    out: Path = typer.Option(..., file_okay=False),
                    model: str = typer.Option(...),
                    effort: str = typer.Option("medium"),
                    prompt: Path | None = typer.Option(None, exists=True, dir_okay=False),
                    reference: Path | None = typer.Option(None, exists=True, dir_okay=False),
                    kicad_cli: str | None = typer.Option(None),
                    codex_cli: str | None = typer.Option(None),
                    profile: str | None = typer.Option(None),
                    timeout: int = typer.Option(900, min=1)):
    """Generate one candidate and optionally score it against a reference."""
    from .harness import run_candidate
    from .reconstruction.runner import evaluate

    try:
        cli = kicad(kicad_cli) if reference else None
        artifact = run_candidate(track, source, out, prompt=prompt, model=model, effort=effort,
                                 binary=codex_cli, profile=profile, timeout=timeout)
        result = {"candidate": str(artifact)}
        exit_code = 0
        if cli and track == "generation":
            report = generation.evaluate(artifact, reference, out / "evaluation", cli)
            result["status"] = report["overall_status"]
            exit_code = {"passed": 0, "failed": 1, "incomplete": 2}[result["status"]]
        elif cli:
            report = evaluate(artifact, reference, out / "evaluation", Path(cli), source_image=source.resolve())
            result.update(status=report["status"], diagnostic_score=report["diagnostic_score"])
            exit_code = 0 if report["passed"] else 1 if report["status"] in {"fail", "invalid_candidate"} else 2
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error(exc)
    echo_result(result)
    raise typer.Exit(exit_code)


if __name__ == "__main__":
    app()
