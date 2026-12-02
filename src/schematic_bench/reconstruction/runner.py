"""Strict version-gated KiCad evaluation; CAD snapshots remain byte-identical."""

from __future__ import annotations

import hashlib
import json
import locale
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from xml.etree.ElementTree import ParseError as ETParseError

from .compare import NetlistEndpointError, compare_graphics, compare_topology, issue
from .document import Document
from .input_version import INPUT_POLICY, REQUIRED_KICAD_VERSION, check_input_version, version_evidence_path
from .render import compare_renders
from .report import write_report
from .similarity import registered_document
from .observable import compare_observable, estimate_observable_registration, visible_network_names
from .annotations import compare_annotations
from .electrical_geometry import electrical_paths, write_geometry_view
from .local_shapes import compare_local_shapes
from .scoring import POLICY, native_quality, nonlinear, path_quality, position_quality, scoring_description


@dataclass(frozen=True)
class EvaluationConfig:
    symbol_position_tolerance_mm: float = 2.54
    angle_tolerance_deg: float = 0.1
    path_tolerance_mm: float = 2.54
    render_tolerance_mm: float = 2.54
    minimum_render_f1: float = 0.9
    render_dpi: int = 200
    command_timeout_seconds: int = 120
    allow_global_registration: bool = True
    allow_visual_identifier_variants: bool = True
    ignore_pin_electrical_types: bool = True

    def __post_init__(self):
        import math
        for name in ("symbol_position_tolerance_mm", "angle_tolerance_deg", "path_tolerance_mm", "render_tolerance_mm"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not 0 < self.minimum_render_f1 <= 1 or not 72 <= self.render_dpi <= 600 or not 1 <= self.command_timeout_seconds <= 600:
            raise ValueError("Invalid render threshold/DPI/timeout")


def file_info(path: Path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"path": str(path.resolve()), "sha256": digest, "bytes": path.stat().st_size}


class EvaluationFailure(Exception):
    def __init__(self, status: str, message: str):
        self.status = status
        super().__init__(message)


class KicadRuntime:
    def __init__(self, executable: Path, artifacts: Path, config: EvaluationConfig, *, allow_missing_candidate_version=False):
        self.executable, self.artifacts, self.config = executable, artifacts, config
        self.commands: list[dict] = []
        self.preprocessing_events: list[dict] = []
        self.input_versions: dict[str, dict] = {}
        self.allow_missing_candidate_version = allow_missing_candidate_version
        self.observed_version: str | None = None
        self._version_verified = False
        self.env = dict(os.environ)
        self.env["KICAD_CONFIG_HOME"] = str(artifacts / "config")
        self.env["LC_ALL"] = "C"
        (artifacts / "config").mkdir(parents=True, exist_ok=True)

    def run(self, *args: str) -> subprocess.CompletedProcess:
        command = [str(self.executable), *map(str, args)]
        encoding = locale.getpreferredencoding(False)
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding=encoding, errors="replace", timeout=self.config.command_timeout_seconds, env=self.env, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.commands.append({"argv": command, "error": str(exc)})
            raise EvaluationFailure("environment_error", f"KiCad process failed: {exc}") from exc
        self.commands.append({"argv": command, "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
        return result

    def check_version(self):
        result = self.run("version")
        observed = result.stdout.strip()
        self.observed_version = observed
        if result.returncode or observed != REQUIRED_KICAD_VERSION:
            raise EvaluationFailure("environment_error", f"KiCad {REQUIRED_KICAD_VERSION} required; observed {observed!r}")
        self._version_verified = True
        return observed

    def validate_input_version(self, path: Path, role: str):
        try:
            evidence = check_input_version(path, allow_missing=role=='candidate' and self.allow_missing_candidate_version)
        except (OSError, UnicodeError, ValueError, IndexError, TypeError, KeyError) as exc:
            raise EvaluationFailure(f"invalid_{role}", str(exc)) from exc
        self.input_versions[role] = evidence
        return evidence

    def prepare(self, path: Path, role: str):
        # Also enforce the gate for direct runtime/self-test callers.
        if not self._version_verified:
            self.check_version()
        evidence = self.validate_input_version(path, role)
        folder = self.artifacts / role
        folder.mkdir()
        snapshot = folder / path.name
        shutil.copy2(path, snapshot)
        project = path.with_suffix(".kicad_pro")
        if project.is_file():
            shutil.copy2(project, folder / project.name)
        evidence_path = version_evidence_path(path)
        if evidence_path.is_file():
            shutil.copy2(evidence_path, folder / evidence_path.name)
        before = file_info(snapshot)["sha256"]
        if before != evidence["schematic_sha256"]:
            raise EvaluationFailure("evaluation_error", f"The {role} input changed after version validation")
        # Parse exactly the supplied bytes; no migration, upgrade or resave.
        try:
            document = Document.read(snapshot, allow_duplicate_identities=role == 'candidate')
            if role == "reference" and not document.symbols:
                raise ValueError("Reference has no native symbols")
        except (ValueError, IndexError, TypeError, KeyError) as exc:
            raise EvaluationFailure(f"invalid_{role}", str(exc)) from exc
        netlist, pdf, erc = folder / "netlist.xml", folder / "render.pdf", folder / "erc.json"
        commands = [
            (netlist, ("sch", "export", "netlist", "--format", "kicadxml", "-o", str(netlist), str(snapshot))),
            (pdf, ("sch", "export", "pdf", "--black-and-white", "--default-font", "KiCad Font", "--exclude-drawing-sheet", "--no-background-color", "-o", str(pdf), str(snapshot))),
            (erc, ("sch", "erc", "--format", "json", "--units", "mm", "--severity-all", "-o", str(erc), str(snapshot))),
        ]
        for target, args in commands:
            result = self.run(*args)
            if file_info(snapshot)["sha256"] != before:
                raise EvaluationFailure("evaluation_error", f"KiCad modified the {role} CAD snapshot during export; evaluation refused")
            if result.returncode or not target.is_file() or not target.stat().st_size:
                raise EvaluationFailure(f"invalid_{role}", f"KiCad {role} export failed: {' '.join(args[:3])}; see logs")
        return document, netlist, pdf, erc, snapshot

    def render_electrical_geometry(self, document: Document, folder: Path):
        schematic, pdf = folder / "electrical-geometry.kicad_sch", folder / "electrical-geometry.pdf"
        write_geometry_view(document, schematic)
        result = self.run("sch", "export", "pdf", "--black-and-white", "--default-font", "KiCad Font", "--exclude-drawing-sheet", "--no-background-color", "-o", str(pdf), str(schematic))
        if result.returncode or not pdf.is_file():
            raise EvaluationFailure("evaluation_error", "Cannot render the electrical-only comparison view; see command logs")
        return pdf


def _erc_summary(path: Path):
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    violations = [v for sheet in payload.get("sheets", []) for v in sheet.get("violations", [])]
    return {"errors": sum(v.get("severity") == "error" for v in violations), "warnings": sum(v.get("severity") == "warning" for v in violations), "violations": violations}


def evaluate(candidate: Path, reference: Path, output: Path, kicad_cli: Path, *, source_image: Path | None = None, config: EvaluationConfig | None = None, allow_missing_candidate_version=False) -> dict:
    config = config or EvaluationConfig()
    candidate, reference, output, kicad_cli = (Path(p).resolve() for p in (candidate, reference, output, kicad_cli))
    output.mkdir(parents=True, exist_ok=True)
    artifacts = output / "runs" / uuid.uuid4().hex
    artifacts.mkdir(parents=True)
    runtime = KicadRuntime(kicad_cli, artifacts, config,allow_missing_candidate_version=allow_missing_candidate_version)
    report = {"schema_version": "1.0", "policy": "faithful-single-sheet-v1", "created_at_utc": datetime.now(timezone.utc).isoformat(), "status": "environment_error", "passed": False, "diagnostic_score": None, "inputs": {}, "identical_inputs": False, "environment": {"required_version": REQUIRED_KICAD_VERSION, "cli_path": str(kicad_cli)}, "config": asdict(config), "checks": {}, "commands": runtime.commands, "artifacts_directory": str(artifacts), "notes": ["Only the final KiCad files are scored; no model IR or claimed connectivity is trusted.", "All gates are mandatory; semantic-only reconstruction fails.", "Hidden properties and drawing-sheet metadata are outside the image-reconstruction target.", "CAD snapshots are byte-identical copies; no upgrade or resave is performed.", "Unknown native graphic types are conservatively compared rather than ignored."]}
    report["policy"] = POLICY
    report["implementation_revision"] = "2026-11-25-v7-candidate-version-exception"
    report["input_policy"] = INPUT_POLICY
    report["input_versions"] = runtime.input_versions
    report['scoring'] = scoring_description()
    report["preprocessing"] = runtime.preprocessing_events
    report["match_label"] = "评价未完成"
    report["notes"] = ["Only image-observable content is scored; hidden names/types/IDs, property storage keys and unit grouping are excluded.", "Visible pin numbers/names identify terminals; otherwise terminals are matched geometrically without consulting connectivity.", "All non-electrical text/decorative positions are unscored and removed from the scored render views.", "Annotation content uses a continuous content-only character F1, independent of object splitting and position.", "Scoring: native 25, electrical terminal geometry 15, connectivity 35, electrical paths 10, annotation text 5, electrical-only render 10.", "Input CAD and full renders are preserved; geometry-only copies never supply the ground-truth netlist."]
    report["notes"].append("CLI must be exactly KiCad 10.0.7; input headers may declare any 10.0-series version, including 10.0. CAD snapshots are byte-identical copies, never migrated, upgraded or resaved.")
    try:
        for role, path in (("reference", reference), ("candidate", candidate)):
            if not path.is_file():
                raise EvaluationFailure(f"invalid_{role}", f"Missing {role} file: {path}")
            report["inputs"][role] = file_info(path)
            project = path.with_suffix(".kicad_pro")
            if project.is_file():
                report["inputs"][role]["project"] = file_info(project)
            evidence_path = version_evidence_path(path)
            if evidence_path.is_file():
                report["inputs"][role]["version_evidence"] = file_info(evidence_path)
        if source_image is not None:
            report["inputs"]["source_image"] = file_info(Path(source_image).resolve())
        report["identical_inputs"] = report["inputs"]["reference"]["sha256"] == report["inputs"]["candidate"]["sha256"]
        if not kicad_cli.is_file():
            raise EvaluationFailure("environment_error", f"KiCad CLI missing: {kicad_cli}")
        report["environment"]["cli_sha256"] = file_info(kicad_cli)["sha256"]
        try:
            runtime.check_version()
        finally:
            report["environment"]["observed_version"] = runtime.observed_version
        # Reject either input before running any schematic export.
        runtime.validate_input_version(reference, "reference")
        runtime.validate_input_version(candidate, "candidate")
        a, net_a, pdf_a, erc_a, snapshot_a = runtime.prepare(reference, "reference")
        b, net_b, pdf_b, erc_b, snapshot_b = runtime.prepare(candidate, "candidate")
        report["normalized_inputs"] = {"reference": file_info(snapshot_a), "candidate": file_info(snapshot_b)}
        report["snapshots_byte_identical"] = all(report["normalized_inputs"][role]["sha256"] == report["inputs"][role]["sha256"] for role in ("reference", "candidate"))
        if not report["snapshots_byte_identical"]:
            raise EvaluationFailure("evaluation_error", "Input changed after its initial hash was recorded")
        report["checks"]["file_validity"] = {"passed": True, "issues": [], "single_sheet": True, "snapshot_format_version": {"reference": str(next(n[1] for n in a.root if isinstance(n, list) and n and n[0] == "version")), "candidate": str(next(n[1] for n in b.root if isinstance(n, list) and n and n[0] == "version"))}}
        registration = estimate_observable_registration(a, b, config.allow_global_registration)
        report["registration"] = registration
        aligned_b = registered_document(b, registration)
        native, layout, aliases_a, aliases_b = compare_observable(a, aligned_b, config.symbol_position_tolerance_mm, config.allow_visual_identifier_variants)
        shapes=compare_local_shapes(a,aligned_b,native['pin_correspondence'],runtime,artifacts/'local-shapes',dpi=config.render_dpi)
        native['local_shapes']=shapes
        for ref,shape in shapes.items():
            if not shape['passed']:native['issues'].append(issue('local_symbol_shape',f'{ref}: local electrical glyph differs',foreground_f1=shape['foreground_f1'],minimum_f1=.9,tolerance_mm=.254))
        native['passed']=not native['issues']
        native_q,native_records=native_quality(a,aligned_b,native,shapes,config.allow_visual_identifier_variants)
        position_q,position_records=position_quality(a,aligned_b,native,config.symbol_position_tolerance_mm)
        native.update(quality=native_q,score_ratio=nonlinear(native_q),component_quality=native_records)
        layout.update(quality=position_q,score_ratio=nonlinear(position_q),component_quality=position_records)
        report["checks"]["native"], report["checks"]["symbol_layout"] = native, layout
        topology = compare_topology(net_a, net_b, a, b, reference_aliases=aliases_a, candidate_aliases=aliases_b, named_net_allowlist=visible_network_names(a) | visible_network_names(b))
        topology["endpoint_identity_policy"] = "visible number/name or spatial unlabelled terminal; hidden metadata excluded; ambiguous candidate occurrences remain unmatched without guessing"
        if not all(re.fullmatch(r'Eeschema '+re.escape(REQUIRED_KICAD_VERSION)+r'(?:-[A-Za-z0-9.\-]+)?',tool) for tool in topology["export_tools"].values()):
            raise EvaluationFailure("environment_error", "Netlist exporter version doesn't match pinned KiCad")
        report["checks"]["topology"] = topology
        path_check = compare_graphics(electrical_paths(a), electrical_paths(aligned_b), config.path_tolerance_mm)
        path_check["issues"] = [i for i in path_check["issues"] if i["code"] in {"wire_path", "bus_path"} or (i["code"] in {"native_object_content", "native_object_position"} and i["message"].startswith("no_connect:"))]
        path_check["passed"] = not path_check["issues"]
        path_q=path_quality(path_check,len(a.objects.get('no_connect',[])),len(aligned_b.objects.get('no_connect',[])))
        path_check.update(quality=path_q,score_ratio=nonlinear(path_q))
        annotations = compare_annotations(a, b)
        report["checks"]["graphics"] = {**path_check, "electrical_geometry_passed": path_check["passed"], "annotation_similarity": annotations["score"], "score": (10 * nonlinear(path_q) + 5 * annotations["score"]) / 15, "score_points": {"electrical_paths": 10 * nonlinear(path_q), "annotation_text": 5 * annotations["score"]}, "non_electrical_positions_scored": False, "annotations": annotations}
        electrical_pdf_a = runtime.render_electrical_geometry(a, snapshot_a.parent)
        electrical_pdf_b = runtime.render_electrical_geometry(b, snapshot_b.parent)
        report["checks"]["render"] = compare_renders(electrical_pdf_a, electrical_pdf_b, artifacts, dpi=config.render_dpi, tolerance_mm=config.render_tolerance_mm, minimum_f1=config.minimum_render_f1, registration=registration)
        report["checks"]["render"].update(scope="electrical shapes/wires/pins only; all text and non-electrical decoration excluded except polarity marks", non_electrical_positions_scored=False, full_reference_pdf=str(pdf_a), full_candidate_pdf=str(pdf_b))
        report["erc"] = {"reference": _erc_summary(erc_a), "candidate": _erc_summary(erc_b), "gates_acceptance": False, "reason": "Source circuit errors are not reconstruction errors; electrical partition and fidelity gates determine acceptance."}
        report["passed"] = all(check["passed"] for check in report["checks"].values())
        report["status"] = "pass" if report["passed"] else "fail"
        report["match_label"] = "完全吻合" if report["passed"] else "未吻合"
        # A reproducible diagnostic only. A high score cannot override one failed gate.
        points = {"native": 25 * nonlinear(native_q), "electrical_positions": 15 * nonlinear(position_q), "connectivity": 35 * topology["quality"], **report["checks"]["graphics"]["score_points"], "electrical_render": 10 * report["checks"]["render"]["foreground_f1"]}
        report["score_breakdown"] = points
        report["diagnostic_score"] = round(sum(points.values()), 4)
    except NetlistEndpointError as exc:
        report['status'] = f'invalid_{exc.role}'
        report['checks']['file_validity'] = {'passed': False, 'issues': [issue(report['status'], str(exc), endpoints=exc.endpoints, reason='同一端子出现在多个互不相连的导出网络，无法建立唯一的网络分区。')]}
    except EvaluationFailure as exc:
        report["status"] = exc.status
        report["checks"]["file_validity"] = {"passed": False, "issues": [issue(exc.status, str(exc))]}
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, ETParseError) as exc:
        report["status"] = "evaluation_error"
        report["checks"]["file_validity"] = {"passed": False, "issues": [issue("evaluation_error", f"{type(exc).__name__}: {exc}")]}
    report['input_policy_exceptions']=[]
    if runtime.input_versions.get('candidate',{}).get('source')=='authorized_missing_header_exception':
        report['input_policy_exceptions'].append({'role':'candidate','rule':'allow_missing_generator_version','authorized':True})
        report['notes'].append('Explicitly authorized input-admission exception: candidate generator_version is absent and remains unknown. Only the CLI is confirmed as 10.0.7; CAD bytes are not modified.')
    write_report(report, output)
    return report
