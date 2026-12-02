"""Shared geometric-similarity policy; no sample names or special-case files."""

from __future__ import annotations

import copy
import math
import re
from collections import Counter

import numpy as np

from .compare import assignment, distance, issue, match_symbols
from .document import Document, placed_pin_geometry, point
from .sexpr import Atom


def visually_equivalent_identifier(left: str | None, right: str | None) -> bool:
    """Allow O/0 ambiguity only in alphabetic identifiers, never quantities.

    Examples: SAOAO / SA0A0 match; 10k / 100k and AO3400 / AO340O don't.
    References, pin numbers and explicit net names do not use this rule.
    """
    if not left or not right or left == right:
        return left == right
    if not re.fullmatch(r"[A-Za-z][A-Za-z0_/-]*", left) or not re.fullmatch(r"[A-Za-z][A-Za-z0_/-]*", right):
        return False
    return left.replace("0", "O") == right.replace("0", "O")


def apply_native_similarity(check: dict, *, allow_identifier_variants: bool, ignore_pin_types: bool):
    remaining, accepted = [], []
    for item in check["issues"]:
        pin_metadata_only = False
        if item["code"] == "pin_definition" and ignore_pin_types:
            a, b = item.get("reference_definition", []), item.get("candidate_definition", [])
            pin_metadata_only = item.get("reference_power") == item.get("candidate_power") and bool(a and b) and Counter((p["number"], p["name"]) for p in a) == Counter((p["number"], p["name"]) for p in b)
        field = item["message"].split(":", 1)[0].rsplit(".", 1)[-1]
        text_variant = item["code"] == "visible_property" and field != "Reference" and allow_identifier_variants and item.get("reference") != item.get("candidate") and visually_equivalent_identifier(item.get("reference"), item.get("candidate"))
        if pin_metadata_only or text_variant:
            accepted.append({**item, "acceptance_reason": "Nonvisual pin electrical types are informational; numbers, names and actual connectivity remain mandatory." if pin_metadata_only else "Alphabetic identifier has an accepted O/0 visual ambiguity; numeric values, references and net names remain strict.", "gates_acceptance": False})
        else:
            remaining.append(item)
    check.update(issues=remaining, passed=not remaining, accepted_differences=accepted)
    return check


def apply_layout_similarity(check: dict, tolerance_mm: float):
    remaining, accepted = [], []
    for item in check["issues"]:
        # PDF reading directions can differ by 180 degrees while short glyphs
        # occupy a geometrically similar region. The raster check still applies.
        bbox_close = item["code"] == "property_position" and item.get("basis") == "KiCad PDF plotted text" and item.get("maximum_box_corner_error_mm", math.inf) <= tolerance_mm + 1e-6
        if bbox_close or item["code"] == "property_style":
            accepted.append({**item, "acceptance_reason": "Actual text must preserve content and remain within its geometric region; font/justification/direction serialization is informational.", "gates_acceptance": False})
        else:
            remaining.append(item)
    check.update(issues=remaining, passed=not remaining, accepted_differences=accepted)
    return check


def apply_graphic_similarity(check: dict, reference: Document | None = None, candidate: Document | None = None, tolerance_mm=2.54, *, reference_text: dict | None = None, candidate_text: dict | None = None):
    remaining, accepted = [], []
    text_evidence = []
    text_tags = {"label", "global_label", "hierarchical_label", "text", "text_box"}
    if reference is not None and candidate is not None:
        for tag in sorted(text_tags):
            a, b = reference.objects.get(tag, []), candidate.objects.get(tag, [])
            left = Counter(str(n[1]) for n in a)
            right = Counter(str(n[1]) for n in b)
            if left != right:
                remaining.append(issue("text_inventory", f"{tag}: visible text content/count differs", reference=dict(left), candidate=dict(right)))
            else:
                for text in left:
                    aa, bb = [(index, n) for index, n in enumerate(a) if str(n[1]) == text], [(index, n) for index, n in enumerate(b) if str(n[1]) == text]
                    # Text boxes may use start/end rather than an at anchor;
                    # their actual geometry is checked by the raster gate.
                    try:
                        positions_a, positions_b = [point(n) for _, n in aa], [point(n) for _, n in bb]
                    except ValueError:
                        continue
                    def error(i, j):
                        ea = (reference_text or {}).get(("object", tag, text, aa[i][0]))
                        eb = (candidate_text or {}).get(("object", tag, text, bb[j][0]))
                        if ea and eb:
                            ba, bc = ea["bbox_mm"], eb["bbox_mm"]
                            return max(distance(ba[:2], bc[:2]), distance(ba[2:], bc[2:])), {"basis": "KiCad PDF plotted text", "reference_bbox_mm": ba, "candidate_bbox_mm": bc}
                        return distance(positions_a[i], positions_b[j]), {"basis": "conservative AST anchor fallback", "reference_position_mm": positions_a[i], "candidate_position_mm": positions_b[j]}
                    for i, j in assignment([[error(i, j)[0] for j in range(len(bb))] for i in range(len(aa))]):
                        delta, evidence = error(i, j)
                        text_evidence.append({"kind": tag, "text": text, "maximum_error_mm": delta, **evidence})
                        if delta > tolerance_mm + 1e-6:
                            remaining.append(issue("text_geometry", f"{tag} {text}: plotted position exceeds geometric tolerance", maximum_error_mm=delta, **evidence))
    for item in check["issues"]:
        geometric_serialization = item["code"] in {"native_graphic", "line_style"}
        junction_representation = item["code"] == "native_object_content" and item["message"].startswith("junction:")
        textual_serialization = reference is not None and candidate is not None and item["code"] in {"native_object_content", "native_object_position"} and item["message"].split(":", 1)[0] in text_tags
        if geometric_serialization or junction_representation or textual_serialization:
            accepted.append({**item, "acceptance_reason": "Electrical connectivity and rendered geometric similarity determine acceptance rather than the exact graphic primitive encoding.", "gates_acceptance": False})
        else:
            remaining.append(item)
    check.update(issues=remaining, passed=not remaining, accepted_differences=accepted, text_layout_evidence=text_evidence)
    return check


def _anchor(symbol):
    ports = [placed_pin_geometry(symbol, pin)[0] for pin in symbol.pins]
    return np.mean(ports, axis=0) if ports else np.asarray(symbol.at)


def estimate_registration(reference: Document, candidate: Document, enabled=True):
    pairs = [(a, b) for a, b in match_symbols(reference, candidate)[0] if not a.ref.startswith("#")]
    transform = {"scale": 1.0, "translation_mm": [0.0, 0.0], "rotation_degrees": 0.0, "method": "identity", "anchor_count": len(pairs), "applied": False}
    if not enabled or not pairs:
        return transform
    a = np.asarray([_anchor(x) for x, _ in pairs])
    b = np.asarray([_anchor(y) for _, y in pairs])
    ratios = []
    indices = np.linspace(0, len(pairs) - 1, min(256, len(pairs)), dtype=int)
    for ii, i in enumerate(indices):
        for j in indices[:ii]:
            da, db = np.linalg.norm(a[i] - a[j]), np.linalg.norm(b[i] - b[j])
            if da > 1e-3 and db > 1e-3:
                ratios.append(float(da / db))
    scale = float(np.median(ratios)) if ratios else 1.0
    if not 0.25 <= scale <= 4.0:
        transform["reason"] = "Estimated uniform scale is outside the permitted 0.25..4 range"
        return transform
    translation = np.median(a - scale * b, axis=0)
    residuals = np.linalg.norm(a - (scale * b + translation), axis=1)
    transform.update(scale=scale, translation_mm=translation.tolist(), method="median pairwise scale and median component-port-centroid translation; no rotation or deformation", applied=True, median_anchor_error_mm=float(np.median(residuals)), maximum_anchor_error_mm=float(residuals.max()))
    return transform


def registered_document(candidate: Document, transform: dict) -> Document:
    """Transform an in-memory view only; original and exported CAD stay intact."""
    scale, (tx, ty) = transform["scale"], transform["translation_mm"]
    if abs(scale - 1) < 1e-12 and abs(tx) < 1e-12 and abs(ty) < 1e-12:
        return candidate
    root = copy.deepcopy(candidate.root)
    point_tags = {"at", "xy", "start", "end", "center", "mid"}
    scalar_tags = {"length", "width", "diameter", "offset", "radius"}

    def visit(node, local=False):
        if not isinstance(node, list) or not node:
            return
        local = local or node[0] == "lib_symbols"
        if node[0] in point_tags and len(node) >= 3:
            node[1] = Atom(str(float(node[1]) * scale + (0 if local else tx)))
            node[2] = Atom(str(float(node[2]) * scale + (0 if local else ty)))
        elif node[0] == "size":
            for i in range(1, len(node)):
                if isinstance(node[i], Atom):
                    node[i] = Atom(str(float(node[i]) * scale))
        elif node[0] in scalar_tags and len(node) > 1 and isinstance(node[1], Atom):
            node[1] = Atom(str(float(node[1]) * scale))
        for part in node:
            if isinstance(part, list):
                visit(part, local)
    visit(root)
    # Resolve transformed cached symbols through the same strict reader. A
    # parser entry point avoids writing the registered view onto the filesystem.
    return Document.from_root(root, candidate.path, allow_duplicate_identities=candidate.allow_duplicate_identities)
