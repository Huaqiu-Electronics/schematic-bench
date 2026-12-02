"""Build the layout-independent readability inputs from the frozen 1125 references."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import NAMESPACE_URL, uuid5
import xml.etree.ElementTree as ET

from ..reconstruction.document import Document, point, symbol_point
from ..reconstruction.sexpr import Atom, canonical, child, children, dumps, loads, unit_style, value


PROBE_LIB = "DatasetProbe:Probe"
PROBE_PREFIX = "ZZLayoutProbe"
SYMBOL_VERSION = Atom("20251024")
PROBE = loads("""(symbol "DatasetProbe:Probe"
  (in_bom yes) (on_board yes)
  (symbol "Probe_1_1"
    (pin passive line (at 0 0 0) (length 0)
      (name "~" (effects (font (size 1.27 1.27))))
      (number "1" (effects (font (size 1.27 1.27)))))))""")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def ordered(value):
    return [int(token) if token.isdigit() else token.casefold()
            for token in re.split(r"(\d+)", value)]


def next_id(kind, source, number):
    return str(uuid5(NAMESPACE_URL, f"{source}:{kind}:{number}"))


def at(x, y, angle=None):
    node = [Atom("at"), Atom(str(x)), Atom(str(y))]
    if angle is not None:
        node.append(Atom(str(angle)))
    return node


def write_sexpr(path, document):
    lines = [f"({document[0]}"]
    lines.extend(f"  {dumps(node)}" for node in document[1:])
    path.write_text("\n".join([*lines, ")", ""]), encoding="utf-8")


def write_library(path, definitions):
    def symbol_lines(node, depth):
        indent = "  " * depth
        yield f"{indent}(symbol {dumps(node[1])}"
        for item in node[2:]:
            if item[0] == "symbol":
                yield from symbol_lines(item, depth + 1)
            else:
                yield f"{indent}  {dumps(item)}"
        yield f"{indent})"

    lines = ["(kicad_symbol_lib", f"  (version {SYMBOL_VERSION})",
             '  (generator "readability_dataset")']
    for definition in definitions:
        lines.extend(symbol_lines(definition, 1))
    path.write_text("\n".join([*lines, ")", ""]), encoding="utf-8")


def run_cli(cli, config, *args):
    config.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [str(cli), *map(str, args)], check=False, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180,
        env={**os.environ, "KICAD_CONFIG_HOME": str(config), "LC_ALL": "C"},
    )
    if result.returncode:
        raise RuntimeError(f"{args}: {result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def read_nets(path):
    root = ET.parse(path).getroot()
    nets = {}
    for element in root.findall("./nets/net"):
        name = element.get("name")
        assert name not in nets, (path, name)
        pins = {(pin.get("ref"), pin.get("pin")): pin.get("pintype", "")
                for pin in element.findall("node")}
        assert len(pins) == len(element), (path, name)
        nets[name] = pins
    return nets


def export_netlist(cli, config, source, target):
    run_cli(cli, config, "sch", "export", "netlist", "--format", "kicadxml", "-o", target, source)
    return read_nets(target)


def export_symbols(document, folder):
    folder.mkdir()
    groups = defaultdict(list)
    for symbol in document.symbols:
        groups[symbol.ref].append(symbol)
    index = {}
    for ref in sorted(groups, key=ordered):
        instances = sorted(groups[ref], key=lambda symbol: symbol.unit)
        first = instances[0]
        assert len({s.lib_id for s in instances}) == 1
        assert not value(first.definition, "extends")
        assert not re.search(r'[<>:"/\\|?*]', ref)
        assert all(value(s.node, "body_style", "1") == str(s.style) for s in instances)
        definition = deepcopy(first.definition)
        definition[1] = ref
        for unit in children(definition, "symbol"):
            unit_number, style = unit_style(unit[1])
            unit[1] = f"{ref}_{unit_number}_{style}"
        props = {prop[1]: prop for prop in children(definition, "property")}
        for name, prop in first.properties.items():
            if name in props:
                props[name][2] = prop[2]
            else:
                new_prop = deepcopy(prop)
                new_prop[new_prop.index(child(new_prop, "at"))] = at(0, 0, 0)
                definition.append(new_prop)
        path = folder / f"{ref}.kicad_sym"
        write_library(path, [definition])
        index[ref] = {
            "file": f"symbols/{path.name}",
            "library_id": first.lib_id,
            "value": first.value,
            "power_symbol": first.power,
            "units": [
                {
                    "unit": s.unit,
                    "body_style": s.style,
                    "pins": sorted(s.pin_numbers, key=ordered),
                    **({"value": s.value} if s.value != first.value else {}),
                    **({"dnp": True} if value(s.node, "dnp") == "yes" else {}),
                }
                for s in instances
            ],
        }
    return index


def verify_symbol_files(cli, config, directory, work, index):
    definitions = {}
    assert len(list(directory.glob("*.kicad_sym"))) == len(index)
    for ref, info in index.items():
        path = directory.parent / info["file"]
        document = loads(path.read_text(encoding="utf-8"))
        assert document[0] == "kicad_symbol_lib" and value(document, "version") == SYMBOL_VERSION
        definition, = children(document, "symbol")
        assert definition[1] == ref and value(definition, "extends") == ""
        assert {p[1]: p[2] for p in children(definition, "property")}["Reference"] == ref
        definitions[ref] = definition
    grouped = work / "all-symbols.kicad_sym"
    checked = work / "all-symbols-kicad-checked.kicad_sym"
    write_library(grouped, definitions.values())
    run_cli(cli, config, "sym", "upgrade", "--force", "-o", checked, grouped)
    parsed = {s[1]: s for s in children(loads(checked.read_text(encoding="utf-8")), "symbol")}
    assert parsed.keys() == definitions.keys()
    for ref, definition in definitions.items():
        persisted = parsed[ref]
        values = {p[1]: p[2] for p in children(persisted, "property")}
        assert values["Reference"] == ref and values["Value"] == index[ref]["value"]
        for tag in ("power", "pin_names", "pin_numbers"):
            assert canonical(child(definition, tag)) == canonical(child(persisted, tag)), (ref, tag)
        original_units = {s[1]: s for s in children(definition, "symbol")}
        parsed_units = {s[1]: s for s in children(persisted, "symbol")}
        assert parsed_units.keys() == original_units.keys(), (ref, parsed_units.keys(), original_units.keys())
        for unit, expected in original_units.items():
            assert canonical(expected) == canonical(parsed_units[unit]), (ref, unit)


def electrical_markers(document):
    markers = defaultdict(list)
    for symbol in document.symbols:
        if symbol.power:
            for pin in symbol.pins:
                xy = symbol_point(symbol, point(pin))
                markers[tuple(round(v, 6) for v in xy)].append(
                    ("power", symbol.ref, str(value(pin, "number"))))
    for tag in ("global_label", "hierarchical_label"):
        for label in document.objects.get(tag, []):
            markers[point(label)].append((tag, str(label[1]), str(value(label, "shape"))))
    return markers


def probe_marks(document, markers, path):
    root = deepcopy(document.root)
    child(root, "lib_symbols").append(PROBE)
    root_path = "/" + str(value(root, "uuid"))
    refs = {}
    for number, xy in enumerate(sorted(markers), 1):
        ref = f"{PROBE_PREFIX}{number}"
        refs[ref] = markers[xy]
        instance = loads(f"""(symbol (lib_id "{PROBE_LIB}") {dumps(at(*xy, 0))}
          (unit 1) (in_bom yes) (on_board yes) (dnp no)
          (uuid "{next_id('symbol', document.path.stem, number)}")
          (property "Reference" "{ref}" {dumps(at(*xy, 0))}
            (effects (font (size 1.27 1.27))))
          (property "Value" "Probe" {dumps(at(*xy, 0))}
            (effects (font (size 1.27 1.27))))
          (pin "1" (uuid "{next_id('pin', document.path.stem, number)}"))
          (instances (project "{document.path.stem}"
            (path "{root_path}" (reference "{ref}") (unit 1)))))""")
        root.append(instance)
    write_sexpr(path, root)
    return refs


def tag_name(name):
    if name.startswith("unconnected-("):
        return "unconnected"
    if name.startswith("Net-("):
        return "anonymous"
    return "named"


def combine_nets(native, probed, markers):
    source_names = {frozenset(pins): name for name, pins in native.items() if pins}
    assert len(source_names) == sum(bool(pins) for pins in native.values())
    nets = {name: dict(pins) for name, pins in native.items()}
    labels = Counter()
    matched = set()
    seen_probes = set()
    for probe_name, probe_pins in probed.items():
        pins = {pin: pin_type for pin, pin_type in probe_pins.items() if pin[0] not in markers}
        if pins:
            name = source_names[frozenset(pins)]
            assert native[name] == pins, (name, native[name], pins)
            matched.add(name)
        else:
            name = probe_name
            assert not nets.get(name), (name, nets[name])
            nets.setdefault(name, {})
        for ref, pin in probe_pins:
            if ref not in markers:
                continue
            assert pin == "1" and ref not in seen_probes, ref
            seen_probes.add(ref)
            for tag, text, detail in markers[ref]:
                if tag == "power":
                    nets[name][(text, detail)] = "power_marker"
                else:
                    labels[tag, text, detail, name] += 1
    assert matched == set(source_names.values()), set(source_names.values()) - matched
    assert seen_probes == markers.keys(), markers.keys() - seen_probes
    return nets, labels


def build_netlist(nets, labels, symbols):
    net_ids = {name: f"N{number:03}" for number, name in enumerate(nets, 1)}
    net_rows = []
    no_connects = []
    seen_pins = set()
    for name, pins in nets.items():
        pin_rows = []
        for (ref, pin), pin_type in sorted(pins.items(), key=lambda row: tuple(map(ordered, row[0]))):
            assert pin in {p for u in symbols[ref]["units"] for p in u["pins"]}, (ref, pin)
            assert (ref, pin) not in seen_pins, (ref, pin)
            seen_pins.add((ref, pin))
            endpoint = {"ref": ref, "pin": pin}
            pin_rows.append(endpoint)
            if pin_type.endswith("+no_connect"):
                no_connects.append(endpoint)
        kind = tag_name(name)
        net_rows.append({"id": net_ids[name], "name": name if PROBE_PREFIX not in name else None,
                         "kind": kind, "pins": pin_rows})
    assert seen_pins == {(ref, pin) for ref, symbol in symbols.items()
                         for unit in symbol["units"] for pin in unit["pins"]}
    grouped_labels = defaultdict(list)
    for (tag, text, shape, name), count in sorted(labels.items()):
        item = {"text": text, "net": net_ids[name], "count": count}
        if shape:
            item["shape"] = shape
        grouped_labels[tag].append(item)
    data = {"nets": net_rows, "no_connect": no_connects}
    if grouped_labels["hierarchical_label"]:
        data["hierarchical_labels"] = grouped_labels["hierarchical_label"]
    return data, grouped_labels["global_label"]


def build_case(cli, output, scratch, reference, source_hash):
    case_dir = output / "cases" / reference.stem
    case_dir.mkdir()
    case_work = scratch / reference.stem
    native_folder = case_work / "original"
    probe_folder = case_work / "probed"
    native_folder.mkdir(parents=True, exist_ok=True)
    probe_folder.mkdir(parents=True, exist_ok=True)
    config = case_work / "config"
    assert digest(reference) == source_hash
    snap = native_folder / reference.name
    shutil.copyfile(reference, snap)
    assert digest(snap) == source_hash
    assert not reference.with_suffix(".kicad_pro").exists()
    document = Document.read(reference)
    symbols = export_symbols(document, case_dir / "symbols")
    write_json(case_dir / "symbols.json", symbols)
    verify_symbol_files(cli, config, case_dir / "symbols", case_work, symbols)
    native = export_netlist(cli, config, snap, native_folder / "netlist.xml")
    label_positions = electrical_markers(document)
    if label_positions:
        probe_path = probe_folder / reference.name
        probes = probe_marks(document, label_positions, probe_path)
        probed = export_netlist(cli, config, probe_path, probe_folder / "netlist.xml")
        nets, labels = combine_nets(native, probed, probes)
    else:
        nets, labels = native, {}
    netlist, globals_ = build_netlist(nets, labels, symbols)
    write_json(case_dir / "netlist.json", netlist)
    if globals_:
        write_json(case_dir / "global_labels.json", globals_)
    assert sum(item["count"] for item in globals_) == len(document.objects.get("global_label", []))
    assert sum(item["count"] for item in netlist.get("hierarchical_labels", [])) == len(
        document.objects.get("hierarchical_label", []))
    assert digest(reference) == digest(snap) == source_hash
    result = {
        "sample_id": reference.stem.split("__")[0],
        "directory": f"cases/{reference.stem}",
        "reference_schematic": reference.name,
        "reference_sha256": source_hash,
        "symbols": len(symbols),
        "symbol_instances": len(document.symbols),
        "power_symbols": sum(s["power_symbol"] for s in symbols.values()),
        "netlist_rows": len(netlist["nets"]),
        "pin_endpoints": sum(len(net["pins"]) for net in netlist["nets"]),
        "global_label_occurrences": sum(item["count"] for item in globals_),
        "no_connect_markers": len(document.objects.get("no_connect", [])),
        "no_connect_pin_endpoints": len(netlist["no_connect"]),
    }
    return result
