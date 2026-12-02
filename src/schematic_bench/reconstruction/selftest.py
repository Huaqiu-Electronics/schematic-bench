"""Positive controls and injected faults for an existing single-page sample."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path

from .document import Document, hidden, point
from .runner import EvaluationConfig, EvaluationFailure, KicadRuntime, evaluate
from .input_version import accepted_input_version
from .sexpr import Atom, child, children, dumps, loads, value


def _write(root: list, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(root) + "\n", encoding="utf-8")


def _segment(template: list, a, b):
    node = copy.deepcopy(template)
    pts = child(node, "pts")
    pts[:] = [Atom("pts"), [Atom("xy"), *map(lambda x: Atom(str(x)), a)], [Atom("xy"), *map(lambda x: Atom(str(x)), b)]]
    uid = child(node, "uuid")
    if uid is not None:
        uid[1] = str(uuid.uuid4())
    return node


def run_self_test(sample: Path, output: Path, kicad_cli: Path, source_image: Path | None = None):
    sample, output, kicad_cli = sample.resolve(), output.resolve(), kicad_cli.resolve()
    output.mkdir(parents=True, exist_ok=True)
    setup_dir = output / "setup" / uuid.uuid4().hex
    setup_dir.mkdir(parents=True)
    runtime = KicadRuntime(kicad_cli, setup_dir, EvaluationConfig())
    runtime.check_version()
    evidence = runtime.validate_input_version(sample, "reference")
    # Synthetic mutations cannot inherit a SHA-256 sidecar from the original.
    # Require a 10.0-series header instead of inventing provenance for them.
    if not accepted_input_version(evidence['generator_version']):
        raise EvaluationFailure("invalid_reference", "Self-test mutations require a 10.0-series generator_version header; hash-bound input evidence cannot be reused for modified fixtures")
    _, _, _, _, snapshot = runtime.prepare(sample, "reference")
    # The baseline is an unchanged copy; only explicit fault fixtures are edited.
    reference = output / "fixtures" / "reference.kicad_sch"
    reference.parent.mkdir(exist_ok=True)
    reference.write_bytes(snapshot.read_bytes())
    baseline = loads(reference.read_text(encoding="utf-8"))
    variants: list[tuple[str, list | str, bool, str]] = []
    variants.append(("identical", copy.deepcopy(baseline), True, "Fake reconstruction copied from reference; pipeline self-check only"))

    node = copy.deepcopy(baseline)
    mapping = {}
    def replace_ids(item):
        if isinstance(item, list):
            return [replace_ids(x) for x in item]
        if isinstance(item, Atom):
            return item
        import re
        def replace(match):
            return mapping.setdefault(match[0], str(uuid.uuid4()))
        return re.sub(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", replace, item)
    variants.append(("uuid_changed", replace_ids(node), True, "Serialization UUIDs must not affect scores"))

    node = copy.deepcopy(baseline)
    symbol = next(s for s in children(node, "symbol") if not str(next(p[2] for p in children(s, "property") if p[1] == "Reference")).startswith("#"))
    footprint = next((p for p in children(symbol, "property") if p[1] == "Footprint"), None)
    if footprint is not None:
        footprint[2] = "Hidden:NotObservableInImage"
        variants.append(("hidden_property_changed", node, True, "A hidden footprint is not an image reconstruction target"))

    node = copy.deepcopy(baseline)
    wires = children(node, "wire")
    first = wires[0]
    pts = children(child(first, "pts"), "xy")
    a, b = [(float(p[1]), float(p[2])) for p in pts]
    mid = tuple((x + y) / 2 for x, y in zip(a, b))
    node.remove(first)
    node.extend([_segment(first, a, mid), _segment(first, mid, b)])
    variants.append(("wire_subdivided", node, True, "Identical drawn path with different segment serialization"))

    from .similarity import registered_document
    scaled = registered_document(Document.from_root(copy.deepcopy(baseline), reference), {"scale": 0.8, "translation_mm": [10.0, 10.0]})
    variants.append(("uniform_scale_translation", scaled.root, True, "Same native circuit globally scaled by 0.8 and translated; geometry should register"))

    node = copy.deepcopy(baseline)
    node.remove(children(node, "wire")[0])
    variants.append(("broken_wire", node, False, "One wire deleted"))

    node = copy.deepcopy(baseline)
    first_symbol = next(s for s in children(node, "symbol") if not str(next(p[2] for p in children(s, "property") if p[1] == "Reference")).startswith("#"))
    next(p for p in children(first_symbol, "property") if p[1] == "Value")[2] += "_WRONG"
    variants.append(("wrong_value", node, False, "One visible component value changed"))

    node = copy.deepcopy(baseline)
    first_symbol = next(s for s in children(node, "symbol") if not str(next(p[2] for p in children(s, "property") if p[1] == "Reference")).startswith("#"))
    child(first_symbol, "at")[1] = Atom(str(float(child(first_symbol, "at")[1]) + 5.08))
    variants.append(("moved_symbol", node, False, "One native component moved by 5.08 mm"))

    node = copy.deepcopy(baseline)
    removable = next(s for s in children(node, "symbol") if not str(next(p[2] for p in children(s, "property") if p[1] == "Reference")).startswith("#"))
    node.remove(removable)
    variants.append(("missing_symbol", node, False, "One native component removed"))

    # Reroute the lowest horizontal segment below all circuit content; endpoint
    # connectivity is preserved, making this a semantic-only negative control.
    node = copy.deepcopy(baseline)
    horizontal = []
    for wire in children(node, "wire"):
        pts = children(child(wire, "pts"), "xy")
        if len(pts) == 2 and float(pts[0][2]) == float(pts[1][2]):
            horizontal.append((float(pts[0][2]), wire))
    if horizontal:
        _, wire = max(horizontal, key=lambda pair: pair[0])
        a, b = [(float(p[1]), float(p[2])) for p in children(child(wire, "pts"), "xy")]
        c, d = (a[0], a[1] + 5.08), (b[0], b[1] + 5.08)
        node.remove(wire)
        node.extend([_segment(wire, a, c), _segment(wire, c, d), _segment(wire, d, b)])
        variants.append(("semantic_only_reroute", node, False, "Same netlist, deliberately different wire layout"))

    node = copy.deepcopy(baseline)
    # A hidden number is intentionally unscored in v5. This negative control
    # must corrupt a number that the reference image actually displays.
    libraries = {str(s[1]): s for s in children(child(node, "lib_symbols"), "symbol")}
    library = next(libraries[str(value(s, "lib_id"))] for s in children(node, "symbol")
                   if not hidden(child(libraries[str(value(s, "lib_id"))], "pin_numbers", ["pin_numbers"]))
                   and any(children(body, "pin") for body in children(libraries[str(value(s, "lib_id"))], "symbol")))
    pin = next(p for body in children(library, "symbol") for p in children(body, "pin"))
    child(pin, "number")[1] = "999"
    variants.append(("wrong_pin_number", node, False, "One image-visible symbol pin number changed"))

    node = copy.deepcopy(baseline)
    node[:] = [item for item in node if not (isinstance(item, list) and item and item[0] in {"symbol", "wire", "junction", "no_connect"})]
    variants.append(("no_native_circuit", node, False, "No native electrical objects remain"))
    variants.append(("malformed_file", "(kicad_sch (version 20260306)", False, "Malformed design must produce a failure report"))

    results = []
    for name, root, expected, description in variants:
        candidate = output / "fixtures" / f"{name}.kicad_sch"
        if isinstance(root, str):
            candidate.write_text(root, encoding="utf-8")
        elif name == "identical":
            candidate.write_bytes(reference.read_bytes())
        else:
            _write(root, candidate)
        report = evaluate(candidate, reference, output / name, kicad_cli, source_image=source_image)
        expectation_met = report["passed"] == expected and report["status"] not in {"environment_error", "evaluation_error", "invalid_reference"}
        if name == "semantic_only_reroute":
            expectation_met = expectation_met and report["checks"].get("topology", {}).get("passed", False)
        results.append({"case": name, "description": description, "expected_pass": expected, "actual_pass": report["passed"], "status": report["status"], "expectation_met": expectation_met, "topology_passed": report["checks"].get("topology", {}).get("passed"), "failed_gates": [k for k, v in report["checks"].items() if not v["passed"]], "report": str(output / name / "report.html")})
        print(f"{'OK' if expectation_met else 'UNEXPECTED'} {name}: {report['status']}", flush=True)
    summary = {"passed": all(r["expectation_met"] for r in results), "cases": len(results), "expectations_met": sum(r["expectation_met"] for r in results), "sample": str(sample), "kicad_version": "10.0.7", "setup_commands": runtime.commands, "results": results}
    (output / "selftest-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 010 样本评价器自检", "", "候选来自参考文件复制或人工故障注入；本报告不代表模型逆向能力。", "", "| 用例 | 预期合格 | 实际状态 | 电气连接通过 | 自检结果 |", "|---|---|---|---|---|"]
    lines += [f"| {r['case']} | {r['expected_pass']} | {r['status']} | {r['topology_passed']} | {'通过' if r['expectation_met'] else '失败'} |" for r in results]
    (output / "selftest-summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary
