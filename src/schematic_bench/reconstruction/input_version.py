"""Accept KiCad 10.0-series inputs without rewriting CAD."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .sexpr import children, loads


REQUIRED_KICAD_VERSION = "10.0.7"
INPUT_POLICY = "10.0-series-no-resave-v2"


def accepted_input_version(version) -> bool:
    return isinstance(version, str) and re.fullmatch(r"10\.0(?:\.\d+(?:-[A-Za-z0-9.\-]+)?)?", version) is not None


def version_evidence_path(path: Path) -> Path:
    return path.with_name(path.name + ".version.json")


def check_input_version(path: Path, *, allow_missing=False) -> dict:
    """Accept a 10.0-series header, or a hash-bound record if no header exists."""
    raw = path.read_bytes()
    root = loads(raw.decode("utf-8-sig"))
    if not root or root[0] != "kicad_sch":
        raise ValueError("Expected a kicad_sch document")
    versions = children(root, "generator_version")
    if len(versions) > 1 or (versions and len(versions[0]) != 2):
        raise ValueError("Ambiguous generator_version metadata")
    declared = str(versions[0][1]) if versions else None
    digest = hashlib.sha256(raw).hexdigest()
    evidence_path = version_evidence_path(path)
    evidence = {"required_version": "10.0", "generator_version": declared,
                "schematic_sha256": digest, "input_policy": INPUT_POLICY}
    if accepted_input_version(declared):
        # The accepted header is sufficient. A legacy patch-evidence sidecar is
        # not required and cannot veto an otherwise eligible 10.0-series file.
        evidence.update(source="schematic_header")
    elif declared is not None:
        raise ValueError(f"Input must declare KiCad 10.0 series; generator_version={declared!r}. Input will not be upgraded or resaved.")
    elif evidence_path.is_file():
        record = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
        if not isinstance(record, dict) or not accepted_input_version(record.get("kicad_version")):
            raise ValueError(f"Version evidence must declare KiCad 10.0 series: {evidence_path}")
        if record.get("schematic_sha256") != digest:
            raise ValueError(f"Version evidence SHA-256 does not match input: {evidence_path}")
        evidence.update(source="sidecar", evidence_file={"path": str(evidence_path.resolve()),
                        "sha256": hashlib.sha256(evidence_path.read_bytes()).hexdigest()})
    elif allow_missing:
        # An explicit run-level exception admits missing metadata without
        # inventing a generator version. Wrong declared versions still reject.
        evidence.update(source='authorized_missing_header_exception',generator_version=None,
                        exception='Missing generator_version explicitly allowed for this candidate; CLI remains pinned to 10.0.7')
    else:
        raise ValueError(
            f"Input must declare KiCad 10.0 series; "
            f"generator_version={declared!r}. Supply {evidence_path.name} with "
            f"kicad_version and schematic_sha256 from the file's verified provenance. "
            "A format date alone is insufficient; input will not be upgraded or resaved."
        )
    return evidence
