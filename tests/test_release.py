"""Exercise the public command entry points and verify the published fixture set."""

import hashlib
import json
from pathlib import Path
import subprocess

import pytest
from typer.testing import CliRunner

from schematic_bench import harness
from schematic_bench.cli import app
from schematic_bench.runtime import executable, version


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/demo"
CLI = CliRunner()


@pytest.fixture(scope="module")
def kicad():
    try:
        cli = executable(None, "kicad-cli", "KICAD_CLI")
        if version(cli, "version") != "10.0.7":
            pytest.skip("Integration demo requires KiCad 10.0.7")
        return cli
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"KiCad unavailable: {exc}")


def test_release_cases_are_complete_and_byte_identical():
    folder = ROOT / "cases"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    observed = set()
    inputs = folder / "generation-inputs"
    assert len(manifest["cases"]) == 19
    assert {p.name for p in inputs.iterdir() if p.is_dir()} == {case["case"] for case in manifest["cases"]}
    for case in manifest["cases"]:
        case_folder = inputs / case["case"]
        expected_inputs = case["generation_inputs_sha256"]
        assert {"symbols.json", "netlist.json"} <= expected_inputs.keys()
        assert set(expected_inputs) == {file.relative_to(case_folder).as_posix()
                                        for file in case_folder.rglob("*") if file.is_file()}
        for name, expected in expected_inputs.items():
            assert hashlib.sha256((case_folder / name).read_bytes()).hexdigest() == expected
        assert len(case["candidate_sha256"]) == 6
        for name, expected in {**case["candidate_sha256"], **case.get("support_sha256", {})}.items():
            assert name not in observed
            observed.add(name)
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected
    assert observed == {p.relative_to(folder).as_posix() for p in folder.rglob("*.kicad_sch")}


@pytest.mark.parametrize("track", ["generation", "reconstruction"])
@pytest.mark.parametrize("candidate,exit_code", [("reference.kicad_sch", 0), ("broken.kicad_sch", 1)])
def test_deterministic_demo(track, candidate, exit_code, kicad, tmp_path):
    out = tmp_path / "report"
    reference = DEMO / "reference.kicad_sch"
    before = reference.read_bytes()
    result = CLI.invoke(app, [track, "evaluate", "--candidate", str(DEMO / candidate),
                              "--reference", str(reference), "--out", str(out), "--kicad-cli", kicad])
    assert result.exit_code == exit_code, (result.output, result.exception)
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert (out / "report.html").is_file()
    assert reference.read_bytes() == before
    if track == "generation":
        assert report["hard_checks"]["netlist_equivalence"]["status"] == ("passed" if exit_code == 0 else "failed")
        assert report["readability_score_100"] is None
    else:
        assert report["passed"] is (exit_code == 0)
        if exit_code == 0:
            assert report["diagnostic_score"] == 100.0
        else:
            assert report["diagnostic_score"] < 100.0


def test_codex_harness_stages_only_generation_inputs(monkeypatch, tmp_path):
    source = tmp_path / "question"
    source.mkdir()
    (source / "symbols").mkdir()
    (source / "symbols/R1.kicad_sym").write_text("fixture", encoding="utf-8")
    for name in ("netlist.json", "symbols.json", "unrelated.txt"):
        (source / name).write_text("{}", encoding="utf-8")

    def fake(workspace, prompt, out, **settings):
        staged = {path.relative_to(workspace).as_posix() for path in workspace.rglob("*") if path.is_file()}
        assert staged == {"symbols/R1.kicad_sym", "symbols.json", "netlist.json"}
        assert settings["sandbox"] == "workspace-write"
        (workspace / "candidate.kicad_sch").write_text("fixture", encoding="utf-8")

    monkeypatch.setattr(harness, "run_codex", fake)
    path = harness.run_candidate("generation", source, tmp_path / "out", model="mock", effort="low")
    assert path.name == "candidate.kicad_sch"
