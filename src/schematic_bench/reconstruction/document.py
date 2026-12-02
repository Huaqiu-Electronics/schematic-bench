"""Read embedded symbols without a device-class whitelist or external libraries."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .sexpr import canonical, child, children, loads, unit_style, value


def point(node: list, tag="at") -> tuple[float, float]:
    item = child(node, tag)
    if item is None or len(item) < 3:
        raise ValueError(f"Missing {tag} position in {node[0]}")
    result = (float(item[1]), float(item[2]))
    if not all(math.isfinite(v) for v in result):
        raise ValueError("Non-finite coordinate")
    return result


def angle(node: list) -> float:
    at = child(node, "at")
    return float(at[3]) % 360 if at and len(at) > 3 else 0.0


def hidden(prop: list) -> bool:
    effects = child(prop, "effects", [])
    # KiCad 10 moves property visibility out of effects to the property itself.
    for container in (prop, effects):
        hide = child(container, "hide")
        if "hide" in container or (hide and (len(hide) == 1 or hide[1] == "yes")):
            return True
    return False


def visible_property(prop: list | None) -> bool:
    """An unhidden empty field draws nothing unless its name is displayed."""
    return bool(prop and not hidden(prop) and (str(prop[2]) != "" or value(prop, "show_name", "no") == "yes"))


@dataclass
class Symbol:
    ref: str
    unit: int
    style: int
    lib_id: str
    node: list
    definition: list
    pins: list[list]
    power: bool
    properties: dict[str, list] = field(default_factory=dict)
    component_id: str | None = None

    @property
    def key(self) -> tuple[str, int, int]:
        return self.ref, self.unit, self.style

    @property
    def at(self):
        return point(self.node)

    @property
    def value(self) -> str:
        prop = self.properties.get("Value")
        return str(prop[2]) if prop else ""

    @property
    def pin_numbers(self) -> set[str]:
        return {str(value(pin, "number")) for pin in self.pins}


@dataclass
class Document:
    path: Path
    root: list
    symbols: list[Symbol]
    objects: dict[str, list[list]]
    allow_duplicate_identities: bool = False

    @classmethod
    def read(cls, path: Path, *, allow_duplicate_identities=False) -> "Document":
        root = loads(path.read_text(encoding="utf-8-sig"))
        return cls.from_root(root, path, allow_duplicate_identities=allow_duplicate_identities)

    @classmethod
    def from_root(cls, root: list, path: Path, *, allow_duplicate_identities=False) -> "Document":
        if not root or root[0] != "kicad_sch":
            raise ValueError("Expected a kicad_sch document")
        if children(root, "sheet"):
            raise ValueError("Only a single sheet is supported; child sheets are out of scope")
        library = child(root, "lib_symbols", ["lib_symbols"])
        definitions = {str(node[1]): node for node in children(library, "symbol")}
        if len(definitions) != len(children(library, "symbol")):
            raise ValueError("Duplicate embedded library identifiers")

        def resolve(lib_id: str, seen: frozenset[str] = frozenset()) -> list:
            if lib_id in seen or lib_id not in definitions:
                raise ValueError(f"Missing/cyclic embedded symbol: {lib_id}")
            definition = definitions[lib_id]
            parent = value(definition, "extends")
            if not parent:
                return definition
            parent_id = str(parent)
            if parent_id not in definitions:
                parent_id = lib_id.rsplit(":", 1)[0] + ":" + parent_id
            inherited = resolve(parent_id, seen | {lib_id})
            return definition + [item for item in inherited[2:] if isinstance(item, list) and item[0] in {"symbol", "power", "pin_names", "pin_numbers"}]

        symbols = []
        seen_keys = set()
        occurrences = Counter()
        occupied_refs = {str(p[2]) for n in children(root, 'symbol') for p in children(n, 'property') if p[1]=='Reference'}
        for node in children(root, "symbol"):
            props = {str(p[1]): p for p in children(node, "property")}
            if "Reference" not in props:
                raise ValueError("Symbol without Reference property")
            ref = str(props["Reference"][2])
            unit, style = int(value(node, "unit", 1)), int(value(node, "convert", 1))
            lib_id = str(value(node, "lib_id"))
            definition = resolve(lib_id)
            pins = []
            for body in children(definition, "symbol"):
                us = unit_style(str(body[1]))
                if us is None:
                    raise ValueError(f"Unrecognized embedded unit name: {body[1]}")
                if us[0] in (0, unit) and us[1] in (0, style):
                    pins.extend(children(body, "pin"))
            symbol = Symbol(ref, unit, style, lib_id, node, definition, pins, child(definition, "power") is not None, props)
            if symbol.key in seen_keys and not allow_duplicate_identities:
                raise ValueError(f"Duplicate reference/unit/style: {symbol.key}")
            # The nth occurrence of each unit belongs to the nth physical
            # component. Distinct units of a legitimate multiunit component
            # remain grouped; repeating unit 1 creates another occurrence.
            occurrence = occurrences[(ref, unit)]
            occurrences[(ref, unit)] += 1
            component_id = ref if occurrence == 0 else f'@occurrence:{ref}:{occurrence + 1}'
            while occurrence and component_id in occupied_refs:
                component_id = '@' + component_id
            symbol.component_id = component_id
            seen_keys.add(symbol.key)
            point(node)
            symbols.append(symbol)
        ignored = {"symbol", "lib_symbols", "version", "generator", "generator_version", "uuid", "paper", "title_block", "sheet_instances", "symbol_instances", "embedded_fonts", "embedded_files"}
        objects: dict[str, list[list]] = {}
        for node in root[1:]:
            if isinstance(node, list) and node and node[0] not in ignored:
                objects.setdefault(str(node[0]), []).append(node)
        return cls(path, root, symbols, objects, allow_duplicate_identities)

    def segments(self, kind="wire") -> list[tuple[tuple[float, float], tuple[float, float]]]:
        result = []
        for node in self.objects.get(kind, []):
            pts = child(node, "pts", [])
            points = [(float(p[1]), float(p[2])) for p in children(pts, "xy")]
            if len(points) < 2 or not all(math.isfinite(v) for p in points for v in p):
                raise ValueError(f"Invalid {kind} point list")
            result.extend(zip(points, points[1:]))
        return result

    @property
    def counts(self):
        return {"symbol_instances": len(self.symbols), "physical_components": len({s.component_id or s.ref for s in self.symbols if not s.ref.startswith("#")}), "pin_endpoints": len({(s.component_id or s.ref, p) for s in self.symbols for p in s.pin_numbers}), "pin_occurrences":sum(len(s.pins) for s in self.symbols), **{tag: len(nodes) for tag, nodes in self.objects.items()}}


def pin_signature(pin: list):
    """Electrical identity; local coordinates are normalized separately."""
    return (str(value(pin, "number")), str(value(pin, "name")), str(pin[1]))


def symbol_point(symbol: Symbol, local: tuple[float, float]):
    """Map library coordinates (+Y up) onto the placed sheet (+Y down)."""
    x, y = local
    radians = math.radians(angle(symbol.node))
    cosine, sine = math.cos(radians), math.sin(radians)
    sheet_x, sheet_y = cosine * x - sine * y, -sine * x - cosine * y
    # KiCad's serialized instance mirrors act on sheet axes AFTER rotation.
    mirror = str(value(symbol.node, "mirror"))
    if "x" in mirror:
        sheet_y = -sheet_y
    if "y" in mirror:
        sheet_x = -sheet_x
    return (symbol.at[0] + sheet_x, symbol.at[1] + sheet_y)


def placed_pin_geometry(symbol: Symbol, pin: list):
    start = point(pin)
    radians = math.radians(angle(pin))
    length = float(value(pin, "length", 0))
    end = (start[0] + length * math.cos(radians), start[1] + length * math.sin(radians))
    return symbol_point(symbol, start), symbol_point(symbol, end)
