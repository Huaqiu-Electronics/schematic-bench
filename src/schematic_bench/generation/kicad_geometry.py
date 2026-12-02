"""Check placed KiCad symbol geometry in millimetres."""

import math
from dataclasses import dataclass

from shapely.errors import GEOSException
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from .kicad_sexpr import child, children, embedded_symbol_name, page_contents, unit_style, value

CHECKS = ("no_wire_through_symbols", "no_symbol_overlap", "symbols_within_sheet")
TOLERANCE = 0.01
DEFAULT_STROKE = 0.1524
PAGE_SIZES = {
    "A0": (1189, 841), "A1": (841, 594), "A2": (594, 420),
    "A3": (420, 297), "A4": (297, 210), "A5": (210, 148),
    "A": (279.4, 215.9), "B": (431.8, 279.4), "C": (558.8, 431.8),
    "D": (863.6, 558.8), "E": (1117.6, 863.6),
    "USLetter": (279.4, 215.9), "USLegal": (355.6, 215.9), "USLedger": (431.8, 279.4),
}


def coordinates(values):
    x, y = map(float, values[:2])
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError("Non-finite coordinates")
    return x, y


def xy(node, tag):
    return coordinates(child(node, tag, [])[1:])


def points(node):
    return [coordinates(item[1:]) for item in children(child(node, "pts", []), "xy")]


def page_size(root):
    paper = child(root, "paper", ["paper", "A4"])
    if paper[1] == "User":
        width, height = coordinates(paper[2:])
    elif paper[1] in PAGE_SIZES:
        width, height = PAGE_SIZES[paper[1]]
    else:
        raise ValueError(f"Unknown paper size {paper[1]}")
    if min(width, height) <= 0:
        raise ValueError("Invalid paper dimensions")
    if paper[1] != "User" and "portrait" in paper[2:]:
        width, height = height, width
    return width, height


def placement(node):
    """Map library points to sheet axes, as in schematic_agent.evaluation.document."""
    ox, oy = xy(node, "at")
    at = child(node, "at")
    angle = math.radians(float(at[3])) if len(at) > 3 else 0
    c, s = math.cos(angle), math.sin(angle)
    mirror = value(node, "mirror")
    mx, my = (-1 if mirror == "y" else 1), (-1 if mirror == "x" else 1)

    def transform(p):
        x, y = p
        return ox + mx * (c * x - s * y), oy + my * (-s * x - c * y)

    return transform


def arc_points(start, middle, end):
    ax, ay = start
    bx, by = middle[0] - ax, middle[1] - ay
    cx, cy = end[0] - ax, end[1] - ay
    det = 2 * (bx * cy - by * cx)
    if abs(det) < 1e-12:
        return [start, middle, end]
    u = (cy * (bx * bx + by * by) - by * (cx * cx + cy * cy)) / det
    v = (bx * (cx * cx + cy * cy) - cx * (bx * bx + by * by)) / det
    radius = math.hypot(u, v)
    angle = math.atan2(-v, -u)
    middle_angle = (math.atan2(by - v, bx - u) - angle) % math.tau
    sweep = (math.atan2(cy - v, cx - u) - angle) % math.tau
    if middle_angle > sweep:
        sweep -= math.tau
    step = 2 * math.acos(max(-1, 1 - TOLERANCE / (4 * radius)))
    count = max(2, math.ceil(abs(sweep) / step))
    angles = [angle + sweep * i / count for i in range(1, count)]
    return [start, *((ax + u + radius * math.cos(a), ay + v + radius * math.sin(a))
                     for a in angles), end]


def bezier_points(a, b, c, d):
    chord = LineString([a, d]) if a != d else Point(a)
    if max(chord.distance(Point(b)), chord.distance(Point(c))) <= TOLERANCE / 4:
        return [a, d]

    def midpoint(left, right):
        return ((left[0] + right[0]) / 2, (left[1] + right[1]) / 2)

    ab, bc, cd = midpoint(a, b), midpoint(b, c), midpoint(c, d)
    abc, bcd = midpoint(ab, bc), midpoint(bc, cd)
    center = midpoint(abc, bcd)
    return bezier_points(a, ab, abc, center)[:-1] + bezier_points(center, bcd, cd, d)


def graphic(item, transform):
    tag = item[0]
    if tag == "rectangle":
        x, y = xy(item, "start")
        u, v = xy(item, "end")
        path = [(x, y), (u, y), (u, v), (x, v), (x, y)]
    elif tag == "circle":
        x, y = xy(item, "center")
        radius = float(value(item, "radius"))
        if not math.isfinite(radius) or radius <= 0:
            raise ValueError("Invalid circle radius")
        # Cardinal points are retained so circle bounds do not depend on sampling.
        step = 2 * math.acos(max(-1, 1 - TOLERANCE / (4 * radius)))
        count = 4 * max(8, math.ceil(math.tau / (4 * step)))
        path = [(x + radius * math.cos(i * math.tau / count),
                 y + radius * math.sin(i * math.tau / count)) for i in range(count)]
        path.append(path[0])
    elif tag == "arc":
        path = arc_points(*(xy(item, part) for part in ("start", "mid", "end")))
    elif tag in ("bezier", "curve"):
        path = bezier_points(*points(item))
    elif tag == "polyline":
        path = points(item)
    else:
        raise ValueError(f"Unsupported symbol graphic {tag}")
    if len(path) < 2:
        raise ValueError(f"Incomplete {tag} graphic")
    line = LineString([transform(p) for p in path])
    fill = value(child(item, "fill", []), "type", "none")
    region = Polygon(line.coords).buffer(0) if len(path) >= 3 and fill != "none" else None
    width = float(value(child(item, "stroke", []), "width", 0))
    if not math.isfinite(width):
        raise ValueError(f"Invalid {tag} stroke")
    ink = line.buffer((width or DEFAULT_STROKE) / 2) if width >= 0 else GeometryCollection()
    return line, region, ink


def hidden(node):
    effects = child(node, "effects", [])
    return any("hide" in container or child(container, "hide") == ["hide"]
               or value(container, "hide") == "yes" for container in (node, effects))


def symbol_units(library, lib_id, ancestors=()):
    if lib_id not in library or lib_id in ancestors:
        raise ValueError(f"Missing or cyclic embedded symbol {lib_id}")
    definition = library[lib_id]
    parent = value(definition, "extends")
    units = children(definition, "symbol")
    if parent:
        if parent not in library and ":" in lib_id:
            parent = lib_id.rsplit(":", 1)[0] + ":" + parent
        units += symbol_units(library, parent, (*ancestors, lib_id))
    return units


@dataclass
class PlacedSymbol:
    ref: str
    unit: int
    uuid: str
    body: object
    extent: object
    pins: list

    def identity(self):
        return {"reference": self.ref, "unit": self.unit, "uuid": self.uuid}


def symbol_geometry(node, library, ref):
    transform = placement(node)
    unit = int(value(node, "unit", 1))
    style = int(value(node, "body_style", value(node, "convert", 1)))
    lib_id = embedded_symbol_name(node)
    units = []
    for entry in symbol_units(library, lib_id):
        variant = unit_style(entry[1])
        if variant is None:
            raise ValueError(f"Invalid symbol unit {entry[1]}")
        if variant[0] in (0, unit) and variant[1] in (0, style):
            units.append(entry)
    if not units:
        raise ValueError(f"No embedded graphics or pins for {lib_id}, unit {unit}, style {style}")

    outlines, fills, ink, pin_shapes, pins = [], [], [], [], []
    for entry in units:
        for item in entry[2:]:
            if item[0] == "text":
                continue
            if item[0] != "pin":
                outline, fill, stroke = graphic(item, transform)
                outlines.append(outline)
                if fill is not None:
                    fills.append(fill)
                ink.append(stroke)
                continue
            start = xy(item, "at")
            pin_at = child(item, "at")
            angle = math.radians(float(pin_at[3])) if len(pin_at) > 3 else 0
            length = float(value(item, "length", 0))
            if not math.isfinite(length) or length < 0:
                raise ValueError("Invalid pin length")
            pin = transform(start)
            pins.append(pin)
            if hidden(item):
                continue
            if length:
                end = transform((start[0] + length * math.cos(angle), start[1] + length * math.sin(angle)))
                pin_shapes.append(LineString([pin, end]).buffer(DEFAULT_STROKE / 2, cap_style="flat"))
            else:
                pin_shapes.append(Point(pin))

    lines = unary_union(outlines)
    closed = unary_union([*polygonize(lines), *fills])
    # Open symbols such as capacitors or zigzag resistors occupy the space between their strokes.
    body = unary_union([lines.convex_hull, *ink]) if closed.is_empty else closed
    if not closed.is_empty:
        # Free strokes attached to a closed body still occupy space. Stroke thickness
        # along the closed boundary is used for page bounds, where it can be clipped.
        free_strokes = lines.difference(closed)
        body = unary_union([body, free_strokes.buffer(DEFAULT_STROKE / 2)])
    extent = unary_union([body, *ink, *pin_shapes])
    if extent.is_empty:
        extent = Point(transform((0, 0)))
    return PlacedSymbol(ref, unit, value(node, "uuid", value(node, "tstamp")), body, extent, pins)


def round_bounds(bounds):
    return [round(v, 4) for v in bounds]


def inspect_page(root, issues, unresolved):
    symbols = []
    library = {entry[1]: entry for entry in children(child(root, "lib_symbols", []), "symbol")}
    for node in children(root, "symbol"):
        ref = next((prop[2] for prop in children(node, "property") if prop[1] == "Reference"), "?")
        try:
            symbols.append(symbol_geometry(node, library, ref))
        except (GEOSException, IndexError, TypeError, ValueError, ArithmeticError) as exc:
            for name in CHECKS:
                unresolved[name].append({"reference": ref, "reason": str(exc)})

    try:
        width, height = page_size(root)
        page = box(0, 0, width, height).buffer(TOLERANCE, join_style="mitre")
        for symbol in symbols:
            if not page.covers(symbol.extent):
                issues["symbols_within_sheet"].append({
                    "symbol": symbol.identity(), "symbol_bounds_mm": round_bounds(symbol.extent.bounds),
                    "sheet_size_mm": [width, height],
                })
    except (IndexError, ValueError) as exc:
        unresolved["symbols_within_sheet"].append({"reason": str(exc)})

    interiors = [symbol.body.buffer(-TOLERANCE) for symbol in symbols]
    index = STRtree(interiors)
    for i, body in enumerate(interiors):
        for j in sorted(index.query(body, predicate="intersects")):
            if j <= i:
                continue
            contact = body.intersection(interiors[j])
            if contact.area > TOLERANCE ** 2:
                issues["no_symbol_overlap"].append({
                    "symbols": [symbols[i].identity(), symbols[j].identity()],
                    "overlap_bounds_mm": round_bounds(contact.bounds),
                })

    for wire in children(root, "wire"):
        try:
            path = points(wire)
            if len(path) < 2:
                raise ValueError("Incomplete wire")
            line = LineString(path)
        except (IndexError, ValueError) as exc:
            unresolved["no_wire_through_symbols"].append({"reason": str(exc)})
            continue
        for i in sorted(index.query(line, predicate="intersects")):
            symbol = symbols[i]
            contact = interiors[i].intersection(line)
            for endpoint in (path[0], path[-1]):
                if any(math.dist(endpoint, pin) <= TOLERANCE for pin in symbol.pins):
                    contact = contact.difference(Point(endpoint).buffer(DEFAULT_STROKE))
            if contact.length > TOLERANCE:
                issues["no_wire_through_symbols"].append({
                    "symbol": symbol.identity(), "wire_uuid": value(wire, "uuid", value(wire, "tstamp")),
                    "wire_points_mm": path, "crossing_bounds_mm": round_bounds(contact.bounds),
                })


def geometry_checks(candidate, source):
    issues = {name: [] for name in CHECKS}
    unresolved = {name: [] for name in CHECKS}
    for path, root, error in page_contents(candidate, candidate.parent, set()):
        page_issues = {name: [] for name in CHECKS}
        page_unresolved = {name: [] for name in CHECKS}
        try:
            if not error:
                inspect_page(root, page_issues, page_unresolved)
        except (GEOSException, IndexError, OSError, ValueError) as exc:
            error = str(exc)
        for name in CHECKS:
            if error:
                page_unresolved[name].append({"reason": error})
            issues[name].extend({"sheet": str(path), **item} for item in page_issues[name])
            unresolved[name].extend({"sheet": str(path), **item} for item in page_unresolved[name])
    return {
        name: {"status": "failed" if issues[name] else "unknown" if unresolved[name] else "passed",
               "source": source, "issues": issues[name], "unresolved": unresolved[name]}
        for name in CHECKS
    }
