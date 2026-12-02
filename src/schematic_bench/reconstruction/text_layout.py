"""Read plotted field geometry, including owner mirrors and justification."""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path

import pymupdf

from .compare import assignment, distance
from .document import Document, point, visible_property
from .sexpr import child, value


def property_key(symbol, name):
    return (symbol.ref, symbol.unit, symbol.style, name)


def read_property_layout(pdf: Path, document: Document, *, include_objects=False):
    spans_by_text = defaultdict(list)
    deduplicated = set()
    with pymupdf.open(pdf) as source:
        for block in source[0].get_text("dict")["blocks"]:
            if "lines" not in block:
                continue
            for line in block["lines"]:
                spans = list(line["spans"])
                # KiCad stroke-font indexing often splits captions at spaces.
                # Keep individual spans (pin/field labels may share a line) AND
                # the complete line so a multiword caption has one real bbox.
                if len(spans) > 1:
                    boxes = [s["bbox"] for s in spans]
                    spans.append({"text": "".join(s["text"] for s in spans), "bbox": (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)), "size": max(s["size"] for s in spans)})
                for span in spans:
                    text = span["text"]
                    bbox = tuple(float(v) * 25.4 / 72 for v in span["bbox"])
                    direction = tuple(float(v) for v in line["dir"])
                    key = (text, tuple(round(v, 4) for v in bbox), tuple(round(v, 6) for v in direction))
                    # DNP symbols can emit the same searchable text twice.
                    if key in deduplicated:
                        continue
                    deduplicated.add(key)
                    spans_by_text[text].append({"bbox_mm": bbox, "direction": direction, "size_mm": float(span["size"]) * 25.4 / 72})
    fields = defaultdict(list)
    for symbol in document.symbols:
        for name, prop in symbol.properties.items():
            if not visible_property(prop) or (name == "Reference" and symbol.ref.startswith("#")):
                continue
            text = str(prop[2])
            if value(prop, "show_name", "no") == "yes":
                text = name + ": " + text
            if text:
                fields[text].append((symbol, name, prop))
    if include_objects:
        for tag in ("label", "global_label", "hierarchical_label", "text", "text_box"):
            for index, node in enumerate(document.objects.get(tag, [])):
                if len(node) > 1 and isinstance(node[1], str) and node[1] and child(node, "at") is not None:
                    fields[str(node[1])].append((None, (tag, index), node))
    result = {}
    for text, group in fields.items():
        spans = spans_by_text.get(text, [])
        centers = [((s["bbox_mm"][0] + s["bbox_mm"][2]) / 2, (s["bbox_mm"][1] + s["bbox_mm"][3]) / 2) for s in spans]
        pairs = assignment([[distance(point(prop), center) for center in centers] for _, _, prop in group])
        for i, j in pairs:
            symbol, name, prop = group[i]
            span = spans[j]
            box = span["bbox_mm"]
            # Do not match a missing field to a remote pin label of the same text.
            maximum_anchor_distance = max(5.0, math.hypot(box[2] - box[0], box[3] - box[1]) / 2 + 5.0)
            anchor_distance = distance(point(prop), centers[j])
            if anchor_distance <= maximum_anchor_distance:
                key = property_key(symbol, name) if symbol is not None else ("object", name[0], text, name[1])
                result[key] = {**span, "text": text, "basis": "KiCad PDF plotted text", "anchor_assignment_distance_mm": anchor_distance}
    return result
