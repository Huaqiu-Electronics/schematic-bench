"""Optional non-interactive Codex runner for isolated benchmark cases."""

import hashlib
from importlib.resources import files
import json
from pathlib import Path
import shutil
import subprocess

from .runtime import executable, version, write_json


def resource(name: str) -> str:
    return files("schematic_bench.resources").joinpath(name).read_text(encoding="utf-8")


def run_codex(workspace: Path, prompt: str, out: Path, *, model: str,
              effort: str, sandbox: str, binary: str | None = None,
              profile: str | None = None, images: tuple[Path, ...] = (),
              schema: dict | None = None, timeout: int = 900) -> Path:
    cli = executable(binary, "codex", "CODEX_CLI")
    cli_version = version(cli, "--version")
    final = out / "codex-response.txt"
    command = [cli, "exec", "--json", "--ephemeral", "--skip-git-repo-check",
               "--sandbox", sandbox, "--cd", str(workspace), "--model", model,
               "--config", f"model_reasoning_effort={json.dumps(effort)}", "-o", str(final)]
    if profile:
        command.extend(["--profile", profile])
    if schema is not None:
        schema_path = out / "response-schema.json"
        write_json(schema_path, schema)
        command.extend(["--output-schema", str(schema_path)])
    for image in images:
        command.extend(["--image", str(image)])
    metadata = {"harness": "codex-exec", "codex_version": cli_version, "model": model,
                "effort": effort, "profile": profile, "sandbox": sandbox,
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                "images": [{"file": image.name, "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}
                           for image in images]}
    log = out / "codex-events.jsonl"
    with log.open("w", encoding="utf-8") as stdout, (out / "codex-stderr.log").open("w", encoding="utf-8") as stderr:
        try:
            process = subprocess.run([*command, "-"], cwd=workspace, input=prompt,
                                     encoding="utf-8", stdout=stdout, stderr=stderr,
                                     timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            write_json(out / "codex-run.json", {**metadata, "status": "timeout"})
            raise ValueError(f"Codex timed out after {timeout} seconds. See {log}.") from exc
    write_json(out / "codex-run.json", {**metadata, "returncode": process.returncode})
    if process.returncode or not final.is_file():
        raise ValueError(f"Codex did not complete (exit {process.returncode}). See {log} and codex-stderr.log.")
    return final


def run_candidate(track: str, source: Path, out: Path, *, prompt: Path | None = None,
                  **codex_settings) -> Path:
    source = source.resolve(strict=True)
    if track == "generation":
        required = ("symbols.json", "netlist.json")
        optional = ("global_labels.json",)
        if not source.is_dir() or any(not (source / name).is_file() for name in required):
            raise ValueError("Generation input must be a case directory containing symbols.json and netlist.json.")
        symbols = source / "symbols"
        if not symbols.is_dir() or symbols.is_symlink():
            raise ValueError("Generation input must include a symbols/ directory.")
        paths = [source / name for name in (*required, *optional) if (source / name).is_file()]
        paths.extend(sorted(symbols.glob("*.kicad_sym")))
        if any(path.is_symlink() for path in paths):
            raise ValueError("Use ordinary files for the generation case inputs.")
    elif track == "reconstruction":
        if not source.is_file() or source.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            raise ValueError("Reconstruction input must be a PNG or JPEG image.")
        paths = [source]
    else:
        raise ValueError("Track must be generation or reconstruction.")

    task = prompt.read_text(encoding="utf-8") if prompt else resource(f"{track}-prompt.txt")
    out = out.resolve()
    workspace = out / "workspace"
    workspace.mkdir(parents=True, exist_ok=False)
    copied = []
    for path in paths:
        relative = path.relative_to(source) if source.is_dir() else Path(f"source{path.suffix.lower()}")
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied.append(target)
    write_json(out / "inputs.json", [{"file": path.relative_to(workspace).as_posix(),
                                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                                     for path in copied])
    images = (copied[0],) if track == "reconstruction" else ()
    run_codex(workspace, task, out, sandbox="workspace-write", images=images, **codex_settings)
    artifact = workspace / "candidate.kicad_sch"
    if not artifact.is_file() or artifact.is_symlink() or artifact.stat().st_size == 0:
        raise ValueError("Codex completed without writing a nonempty candidate.kicad_sch.")
    return artifact
