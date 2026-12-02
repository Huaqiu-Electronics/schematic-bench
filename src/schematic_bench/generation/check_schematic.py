#!/usr/bin/env python3
"""Run the mandatory KiCad netlist and layout checks for a schematic review."""

import argparse
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .kicad_sexpr import page_contents
from .score_report import HARD_CHECK_IDS


class AmbiguousNetlist(ValueError):
    """The export doesn't identify a unique component or endpoint membership."""


def require_complete_schematic(schematic):
    """A partial export can omit a missing child sheet without reporting an error."""
    for path, _, error in page_contents(schematic, schematic.parent, set()):
        if error:
            raise ValueError(f"{path}: {error}")


def read_netlist(path):
    """Read component references and endpoint groups from KiCad XML."""
    root = ET.parse(path).getroot()
    components = root.find("components")
    nets = root.find("nets")
    if root.tag != "export" or components is None or nets is None:
        raise ValueError("Invalid KiCad XML netlist: expected export/components and export/nets")

    refs = set()
    for component in components.findall("comp"):
        ref = component.get("ref")
        if not ref or ref in refs or ref.endswith("?"):
            raise AmbiguousNetlist(f"Missing, repeated or unannotated component reference: {ref!r}")
        refs.add(ref)

    partition, seen = set(), set()
    for net in nets.findall("net"):
        endpoints = set()
        for node in net.findall("node"):
            ref, pin = node.get("ref"), node.get("pin")
            if ref not in refs or not pin:
                raise AmbiguousNetlist(f"Invalid exported endpoint: {(ref, pin)!r}")
            endpoints.add((ref, pin))
        repeated = endpoints & seen
        if repeated:
            raise AmbiguousNetlist(f"Endpoints on multiple exported nets: {sorted(repeated)!r}")
        if not endpoints:
            continue

        seen.update(endpoints)
        partition.add(tuple(sorted(endpoints)))
    return refs, partition, root.findtext("design/tool")


def compare_netlists(reference, candidate):
    ref_components, ref_partition, ref_tool = reference
    cand_components, cand_partition, cand_tool = candidate
    issues = []
    if ref_components != cand_components:
        issues.append({"code": "component_inventory", "missing": sorted(ref_components - cand_components),
                       "unexpected": sorted(cand_components - ref_components)})
    if ref_partition != cand_partition:
        issues.append({"code": "net_partition", "missing_groups": sorted(ref_partition - cand_partition),
                       "unexpected_groups": sorted(cand_partition - ref_partition)})
    return issues, {"reference": ref_tool, "candidate": cand_tool}


def netlist_check(candidate, reference, cli, report_path):
    if reference is None or not reference.is_file():
        return {"status": "not_run", "source": None, "reason": "Reference KiCad schematic is unavailable."}
    if not cli:
        return {"status": "not_run", "source": None, "reason": "KiCad CLI is unavailable."}
    result = {"source": str(report_path), "exports": {}}
    exports = {}
    for role, schematic in (("reference", reference), ("candidate", candidate)):
        output = report_path.parent / f"{role}.xml"
        command = [cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", str(output), str(schematic)]
        result["exports"][role] = {"schematic": str(schematic), "xml": str(output), "command": command}
        try:
            run = subprocess.run(command, cwd=schematic.parent, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=120)
            if run.returncode:
                raise ValueError(f"KiCad CLI exited {run.returncode}: {run.stderr.strip() or run.stdout.strip()}")
            require_complete_schematic(schematic)
            exports[role] = read_netlist(output)
        except AmbiguousNetlist as exc:
            return {**result, "status": "failed" if role == "candidate" else "unknown", "reason": str(exc)}
        except (OSError, subprocess.TimeoutExpired, ET.ParseError, ValueError) as exc:
            return {**result, "status": "unknown", "reason": f"{role}: {exc}"}
    issues, tools = compare_netlists(exports["reference"], exports["candidate"])
    return {**result, "status": "failed" if issues else "passed", "issues": issues, "export_tools": tools}


def run_checks(candidate, reference, cli, report_path):
    if not candidate.is_file():
        return {name: {"status": "not_run", "source": None, "reason": f"Missing candidate: {candidate}"}
                for name in HARD_CHECK_IDS}
    checks = {"netlist_equivalence": netlist_check(candidate, reference, cli, report_path)}
    try:
        from .kicad_geometry import geometry_checks
    except ImportError as exc:
        for name in HARD_CHECK_IDS[1:]:
            checks[name] = {"status": "not_run", "source": None,
                            "reason": f"Shapely 2.x is required to run geometry checks: {exc}"}
    else:
        checks.update(geometry_checks(candidate, str(report_path)))
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--kicad-cli", help="KiCad CLI supplied by the evaluation environment, default: PATH")
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for the report and CLI exports")
    args = parser.parse_args()
    cli = shutil.which(args.kicad_cli or "kicad-cli")
    candidate = args.candidate.resolve()
    reference = args.reference.resolve() if args.reference else None
    if any(path and path.suffix.lower() != ".kicad_sch" for path in (candidate, reference)):
        parser.error("Inputs must be KiCad .kicad_sch files")
    output = args.output_dir.resolve()
    report = output / "hard-checks.json"
    try:
        output.mkdir(parents=True, exist_ok=False)
        results = run_checks(candidate, reference, str(Path(cli).resolve()) if cli else None, report)
        report.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(report)
    statuses = {check["status"] for check in results.values()}
    return 1 if "failed" in statuses else 0 if statuses == {"passed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
