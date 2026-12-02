"""Prepare the 19 historical reference pairs from their public source."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from .reconstruction.input_version import REQUIRED_KICAD_VERSION
from .reconstruction.sexpr import Atom, child, children, dumps, loads, value
from .runtime import version, write_json


DATASET = "bshada/open-schematics"
ROWS = "https://datasets-server.huggingface.co/rows"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(url: str) -> bytes:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "datasets-server.huggingface.co":
        raise ValueError("Unexpected dataset asset URL.")
    with urlopen(url, timeout=90) as response:
        return response.read()


def restore_archive_selections(schematic: Path, source: bytes, recipe: dict) -> None:
    """Reapply the recorded single-sheet preparation on the downloaded copy."""
    if not recipe:
        return
    root = loads(schematic.read_text(encoding="utf-8-sig"))
    original = loads(source.decode("utf-8-sig"))
    reference_path = "/" + str(value(root, "uuid"))
    renamed = recipe.get("references", {})
    removed = set(recipe.get("omit_uuid", []))
    if removed:
        available = {str(value(node, "uuid")) for node in original[1:] if node[0] in {"sheet", "wire"}}
        if not removed <= available:
            raise ValueError(f"{schematic.stem}: a recorded omitted object is missing from the source.")
        root[:] = [root[0], *(node for node in root[1:] if node[0] not in {"sheet", "wire"}
                             or str(value(node, "uuid")) not in removed)]
    if renamed or recipe.get("preserve_units"):
        originals = {str(value(node, "uuid")): node for node in children(original, "symbol")}
        placed = {str(value(node, "uuid")): node for node in children(root, "symbol")}
        if placed.keys() != originals.keys() or not set(renamed) <= placed.keys():
            raise ValueError(f"{schematic.stem}: symbol UUIDs changed unexpectedly during upgrade.")
        selected = placed if recipe.get("preserve_units") else renamed
        for uid in selected:
            node = placed[uid]
            old = originals[uid]
            original_reference = next(prop[2] for prop in children(old, "property") if prop[1] == "Reference")
            reference = renamed.get(uid, original_reference)
            ref_property = next(prop for prop in children(node, "property") if prop[1] == "Reference")
            ref_property[2] = reference
            unit = Atom(str(value(old, "unit", "1")))
            unit_node = child(node, "unit")
            if unit_node is None:
                node.append([Atom("unit"), unit])
            else:
                unit_node[1] = unit
            current = child(node, "instances")
            if current:
                node.remove(current)
            node.append([Atom("instances"), [Atom("project"), schematic.stem, [Atom("path"), reference_path,
                         [Atom("reference"), reference], [Atom("unit"), unit]]]])
    for pin_recipe in recipe.get("pin_numbers", []):
        library = pin_recipe["library_id"]
        definitions = [node for node in children(child(root, "lib_symbols", []), "symbol") if node[1] == library]
        if len(definitions) != 1:
            raise ValueError(f"{schematic.stem}: expected the recorded symbol library definition.")
        pins = {str(value(pin, "name")): pin for part in children(definitions[0], "symbol")
                for pin in children(part, "pin")}
        for name, number in pin_recipe["by_name"].items():
            child(pins[name], "number")[1] = number
        instances = {str(value(pin, "uuid")): pin for node in children(root, "symbol")
                     if value(node, "lib_id") == library for pin in children(node, "pin")}
        for uid, number in pin_recipe["by_uuid"].items():
            instances[uid][1] = number
    schematic.write_text(dumps(root) + "\n", encoding="utf-8", newline="\n")


def reference_pair(entry: dict, folder: Path, cli: str, scratch: Path,
                   local: Path | None) -> dict:
    stem = entry["case"]
    if not stem or Path(stem).name != stem or "/" in stem or "\\" in stem or stem in {".", ".."}:
        raise ValueError("The manifest contains an invalid case name.")
    schematic = folder / f"{stem}.kicad_sch"
    image = folder / f"{stem}.png"
    source_hash = None
    if local:
        cad_bytes = (local / schematic.name).read_bytes()
        png_bytes = (local / image.name).read_bytes()
        if sha256(cad_bytes) != entry["archive_schematic_sha256"]:
            raise ValueError(f"{stem}: local reference does not match the historical archive SHA-256.")
    else:
        query = urlencode({"dataset": DATASET, "config": "default", "split": "train",
                           "offset": entry["row"], "length": 1})
        rows = json.loads(fetch(ROWS + "?" + query))["rows"]
        if len(rows) != 1 or rows[0]["row_idx"] != entry["row"] or rows[0]["row"]["name"] != entry["source_repo"]:
            raise ValueError(f"{stem}: dataset row no longer matches the manifest.")
        row = rows[0]["row"]
        cad_bytes = row["schematic"].encode("utf-8")
        source_hash = sha256(cad_bytes)
        if source_hash != entry["upstream_schematic_sha256"]:
            raise ValueError(f"{stem}: upstream schematic SHA-256 mismatch.")
        png_bytes = fetch(row["schematic_image"]["src"])
    image_key = "archive_image_sha256" if local else "upstream_image_sha256"
    if sha256(png_bytes) != entry[image_key]:
        raise ValueError(f"{stem}: source PNG SHA-256 mismatch.")
    schematic.write_bytes(cad_bytes)
    image.write_bytes(png_bytes)
    if not local:
        config = scratch / stem
        config.mkdir()
        result = subprocess.run([cli, "sch", "upgrade", "--force", str(schematic)],
                                cwd=folder, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
                                env={**os.environ, "KICAD_CONFIG_HOME": str(config)})
        if result.returncode:
            raise ValueError(f"{stem}: KiCad could not prepare the public reference (exit {result.returncode}).")
        restore_archive_selections(schematic, cad_bytes, entry.get("preparation", {}))
    prepared_hash = sha256(schematic.read_bytes())
    return {"case": stem, "schematic": schematic.name, "image": image.name,
            "upstream_schematic_sha256": source_hash, "reference_sha256": prepared_hash,
            "image_sha256": sha256(png_bytes),
            "matches_historical_archive": prepared_hash == entry["archive_schematic_sha256"]
            and sha256(png_bytes) == entry["archive_image_sha256"]}


def prepare(manifest: Path, out: Path, cli: str, *, local: Path | None = None,
            questions: bool = False, case_ids: tuple[str, ...] = ()) -> dict:
    cli_version = version(cli, "version")
    if cli_version != REQUIRED_KICAD_VERSION:
        raise ValueError(f"Data preparation requires KiCad {REQUIRED_KICAD_VERSION}.")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    entries = [entry for entry in data["cases"] if not case_ids or entry["id"] in case_ids]
    missing = set(case_ids) - {entry["id"] for entry in entries}
    if not entries or missing:
        raise ValueError(f"Unknown or empty case selection: {', '.join(sorted(missing))}.")
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    folder = out / "references"
    folder.mkdir()
    with TemporaryDirectory(prefix="schematic-bench-", dir=out) as scratch:
        scratch = Path(scratch)
        with ThreadPoolExecutor(max_workers=3) as worker:
            jobs = [worker.submit(reference_pair, entry, folder, cli, scratch, local) for entry in entries]
            records = [job.result() for job in jobs]
        if questions:
            from .generation.export_case import build_case

            target = out / "generation"
            (target / "cases").mkdir(parents=True)
            with ThreadPoolExecutor(max_workers=3) as worker:
                jobs = [worker.submit(build_case, cli, target, scratch / "questions",
                                      folder / entry["schematic"], entry["reference_sha256"]) for entry in records]
                for record, job in zip(records, jobs, strict=True):
                    try:
                        job.result()
                    except (AssertionError, KeyError, ValueError) as exc:
                        raise ValueError(f"{record['case']}: could not extract the generation case ({exc}).") from exc
    report = {"mode": "historical-local" if local else "upstream-upgraded", "dataset": DATASET,
              "kicad_cli_version": cli_version, "cases": records}
    write_json(out / "provenance.json", report)
    return report
