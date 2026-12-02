"""Build render-only views that cannot penalize non-electrical layout."""

import copy
from pathlib import Path

from .document import Document, hidden, placed_pin_geometry
from .sexpr import Atom, child, children, dumps, value


ELECTRICAL_OBJECTS = {"wire", "bus", "bus_entry", "junction", "no_connect"}
ROOT_METADATA = {"version", "generator", "generator_version", "uuid", "paper", "sheet_instances", "symbol_instances", "embedded_fonts", "embedded_files", "lib_symbols", "symbol"}


def _hide(node):
    node[:] = [n for n in node if n != "hide" and not (isinstance(n, list) and n and n[0] == "hide")]
    effects = child(node, "effects")
    if effects:
        effects[:] = [n for n in effects if n != "hide" and not (isinstance(n, list) and n and n[0] == "hide")]
    node.append([Atom("hide"), Atom("yes")])


def geometry_document(document: Document):
    root = copy.deepcopy(document.root)
    root[:] = [n for n in root if not isinstance(n, list) or not n or n[0] in ROOT_METADATA | ELECTRICAL_OBJECTS]
    for symbol in children(root, "symbol"):
        for prop in children(symbol, "property"):
            _hide(prop)
    library = child(root, "lib_symbols", [Atom("lib_symbols")])
    for definition in children(library, "symbol"):
        for tag in ("pin_names", "pin_numbers"):
            flag = child(definition, tag)
            if flag is None:
                flag = [Atom(tag)]
                definition.append(flag)
            _hide(flag)
        for prop in children(definition, "property"):
            _hide(prop)
        for body in children(definition, "symbol"):
            # Polarity markers belong to the electrical symbol silhouette.
            body[:] = [n for n in body if not (isinstance(n, list) and n and n[0] in {"text", "text_box"} and not (len(n) > 1 and isinstance(n[1], str) and n[1] in {"+", "-", "−"}))]
    return Document.from_root(root, document.path, allow_duplicate_identities=document.allow_duplicate_identities)


def write_geometry_view(document: Document, path: Path):
    view = geometry_document(document)
    root_id = str(value(view.root, "uuid"))
    for symbol in children(view.root, "symbol"):
        symbol[:] = [n for n in symbol if not (isinstance(n, list) and n and n[0] == "instances")]
        ref = next(p[2] for p in children(symbol, "property") if p[1] == "Reference")
        symbol.append([Atom("instances"), [Atom("project"), path.stem, [Atom("path"), "/" + root_id, [Atom("reference"), ref], [Atom("unit"), Atom(str(value(symbol, "unit", 1)))]]]])
    path.write_text(dumps(view.root) + "\n", encoding="utf-8")
    return view


def electrical_paths(document: Document):
    """Include pin strokes: a wire/pin boundary isn't observable in an image."""
    root = copy.deepcopy(document.root)
    root[:] = [n for n in root if not isinstance(n, list) or not n or n[0] in ROOT_METADATA | ELECTRICAL_OBJECTS]
    for symbol in document.symbols:
        for pin in symbol.pins:
            if hidden(pin):
                continue
            a, b = placed_pin_geometry(symbol, pin)
            if a == b:
                continue
            root.append([Atom("wire"), [Atom("pts"), [Atom("xy"), Atom(str(a[0])), Atom(str(a[1]))], [Atom("xy"), Atom(str(b[0])), Atom(str(b[1]))]], [Atom("stroke"), [Atom("width"), Atom("0")], [Atom("type"), Atom("default")]]])
    return Document.from_root(root, document.path, allow_duplicate_identities=document.allow_duplicate_identities)
