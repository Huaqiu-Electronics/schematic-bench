"""Independent semantic, native-object and layout checks on final artifacts."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from .document import Document, Symbol, angle, hidden, pin_signature, placed_pin_geometry, point, visible_property
from .sexpr import canonical, child, children, value


def issue(code: str, message: str, **details) -> dict:
    return {"code": code, "message": message, **details}


def distance(a, b) -> float:
    return math.dist(a, b)


def angle_distance(a, b) -> float:
    return abs((a - b + 180) % 360 - 180)


def match_symbols(reference: Document, candidate: Document):
    """Match visible references first; hidden # references are arbitrary IDs."""
    left = {s.key: s for s in reference.symbols if not s.ref.startswith("#")}
    right = {s.key: s for s in candidate.symbols if not s.ref.startswith("#")}
    matches = [(left[key], right[key]) for key in sorted(left.keys() & right.keys())]
    missing = [left[key] for key in sorted(left.keys() - right.keys())]
    extra = [right[key] for key in sorted(right.keys() - left.keys())]
    remaining_left = [s for s in reference.symbols if s.ref.startswith("#")]
    remaining_right = [s for s in candidate.symbols if s.ref.startswith("#")]
    # Minimum-cost assignment within identical anonymous symbol roles. This
    # doesn't use connectivity, so topology cannot influence the mapping.
    roles = {(s.value, s.unit, s.style, s.power) for s in remaining_left + remaining_right}
    for role in sorted(roles):
        a = [s for s in remaining_left if (s.value, s.unit, s.style, s.power) == role]
        b = [s for s in remaining_right if (s.value, s.unit, s.style, s.power) == role]
        for i, j in assignment([[distance(x.at, y.at) for y in b] for x in a]):
            matches.append((a[i], b[j]))
        used_a = {id(x) for x, _ in matches}
        used_b = {id(y) for _, y in matches}
        missing.extend(x for x in a if id(x) not in used_a)
        extra.extend(y for y in b if id(y) not in used_b)
    return matches, missing, extra


def assignment(cost: list[list[float]]) -> list[tuple[int, int]]:
    """Rectangular Hungarian assignment, avoiding another runtime dependency."""
    if not cost or not cost[0]:
        return []
    matrix = np.asarray(cost, dtype=float)
    transpose = matrix.shape[0] > matrix.shape[1]
    if transpose:
        matrix = matrix.T
    n, m = matrix.shape
    u, v, p, way = np.zeros(n + 1), np.zeros(m + 1), np.zeros(m + 1, dtype=int), np.zeros(m + 1, dtype=int)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minimum, used = np.full(m + 1, np.inf), np.zeros(m + 1, dtype=bool)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], np.inf, 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                current = matrix[i0 - 1, j - 1] - u[i0] - v[j]
                if current < minimum[j]:
                    minimum[j], way[j] = current, j0
                if minimum[j] < delta:
                    delta, j1 = minimum[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minimum[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    pairs = [(int(p[j]) - 1, j - 1) for j in range(1, m + 1) if p[j]]
    return [(j, i) for i, j in pairs] if transpose else pairs


def compare_native(reference: Document, candidate: Document, position_mm: float, angle_deg: float, *, reference_text: dict | None = None, candidate_text: dict | None = None):
    matches, missing, extra = match_symbols(reference, candidate)
    semantic, layout = [], []
    for symbol in missing:
        semantic.append(issue("missing_symbol", f"Missing native symbol {symbol.ref} unit {symbol.unit}", reference_position_mm=symbol.at))
    for symbol in extra:
        semantic.append(issue("extra_symbol", f"Unexpected native symbol {symbol.ref} unit {symbol.unit}", candidate_position_mm=symbol.at))
    position_errors, property_count = [], 0
    rendered_fields_checked, fallback_fields_checked = 0, 0
    representations, field_evidence = [], []
    epsilon_mm = 1e-6
    for a, b in matches:
        origin_delta = distance(a.at, b.at)
        if a.power != b.power or Counter(map(pin_signature, a.pins)) != Counter(map(pin_signature, b.pins)):
            semantic.append(issue("pin_definition", f"{a.ref}: electrical pin numbers, names or types differ", reference_pins=sorted(a.pin_numbers), candidate_pins=sorted(b.pin_numbers), reference_definition=[{"number": pin_signature(p)[0], "name": pin_signature(p)[1], "type": pin_signature(p)[2]} for p in a.pins], candidate_definition=[{"number": pin_signature(p)[0], "name": pin_signature(p)[1], "type": pin_signature(p)[2]} for p in b.pins]))
            semantic[-1].update(reference_power=a.power, candidate_power=b.power)
        # A mirrored custom library can cancel an instance mirror. Compare the
        # actual placed ports and pin lines, not either serialization in isolation.
        moved_pins, pin_errors = [], []
        geometry_key = lambda p: pin_signature(p)[:2]
        same_pin_inventory = Counter(map(geometry_key, a.pins)) == Counter(map(geometry_key, b.pins))
        for signature in sorted(set(map(geometry_key, a.pins)) & set(map(geometry_key, b.pins))):
            left = [placed_pin_geometry(a, p) for p in a.pins if geometry_key(p) == signature]
            right = [placed_pin_geometry(b, p) for p in b.pins if geometry_key(p) == signature]
            for i, j in assignment([[max(distance(x[0], y[0]), distance(x[1], y[1])) for y in right] for x in left]):
                error = max(distance(left[i][0], right[j][0]), distance(left[i][1], right[j][1]))
                pin_errors.append(error)
                if error > position_mm + epsilon_mm:
                    moved_pins.append({"pin": signature[0], "maximum_error_mm": error, "reference_segment_mm": left[i], "candidate_segment_mm": right[j]})
        # Library origins may differ while every actual port stays in place.
        # Only use the raw origin as a fallback when there is no complete port map.
        delta = max(pin_errors) if pin_errors and same_pin_inventory else origin_delta
        position_errors.append(delta)
        if delta > position_mm + epsilon_mm:
            code = "symbol_position" if origin_delta > position_mm + epsilon_mm else "placed_pin_geometry"
            layout.append(issue(code, f"{a.ref}: placed geometry differs by up to {delta:.4f} mm", reference_ref=a.ref, candidate_ref=b.ref, reference_origin_mm=a.at, candidate_origin_mm=b.at, raw_origin_distance_mm=origin_delta, maximum_error_mm=delta, placed_pin_geometry=moved_pins, basis="placed pin geometry" if pin_errors and same_pin_inventory else "symbol origin fallback"))
        if origin_delta > position_mm + epsilon_mm or angle_distance(angle(a.node), angle(b.node)) > angle_deg or value(a.node, "mirror") != value(b.node, "mirror"):
            representations.append({"reference": a.ref, "candidate": b.ref, "reference_angle": angle(a.node), "candidate_angle": angle(b.node), "reference_mirror": str(value(a.node, "mirror")), "candidate_mirror": str(value(b.node, "mirror")), "reference_origin_mm": a.at, "candidate_origin_mm": b.at, "raw_origin_distance_mm": origin_delta, "placed_pin_geometry_equivalent": same_pin_inventory and not moved_pins, "gates_acceptance": False})
        if Counter(map(canonical, children(a.node, "pin"))) != Counter(map(canonical, children(b.node, "pin"))):
            semantic.append(issue("pin_instance", f"{a.ref}: placed pin inventory or alternate pin assignments differ"))
        names = {name for name, prop in a.properties.items() if visible_property(prop)} | {name for name, prop in b.properties.items() if visible_property(prop)}
        for name in sorted(names):
            if name == "Reference" and a.ref.startswith("#"):
                continue
            pa, pb = a.properties.get(name), b.properties.get(name)
            property_count += 1
            if pa is None or pb is None or visible_property(pa) != visible_property(pb) or str(pa[2]) != str(pb[2]):
                semantic.append(issue("visible_property", f"{a.ref}.{name}: visible text/visibility differs", reference=str(pa[2]) if pa else None, candidate=str(pb[2]) if pb else None))
                continue
            evidence_a = (reference_text or {}).get((*a.key, name))
            evidence_b = (candidate_text or {}).get((*b.key, name))
            if evidence_a and evidence_b:
                rendered_fields_checked += 1
                box_a, box_b = evidence_a["bbox_mm"], evidence_b["bbox_mm"]
                delta_box = max(distance(box_a[:2], box_b[:2]), distance(box_a[2:], box_b[2:]))
                da, db = evidence_a["direction"], evidence_b["direction"]
                direction_error = angle_distance(math.degrees(math.atan2(da[1], da[0])), math.degrees(math.atan2(db[1], db[0])))
                evidence = {"reference": a.ref, "candidate": b.ref, "property": name, "basis": "KiCad PDF plotted text", "maximum_box_corner_error_mm": delta_box, "reference_bbox_mm": box_a, "candidate_bbox_mm": box_b, "reference_direction": da, "candidate_direction": db}
                field_evidence.append(evidence)
                if delta_box > position_mm + epsilon_mm or direction_error > angle_deg + 1e-6:
                    layout.append(issue("property_position", f"{a.ref}.{name}: plotted text position/orientation differs", **evidence))
                style_a = canonical(child(pa, "effects", []), drop=frozenset({"uuid", "justify"}))
                style_b = canonical(child(pb, "effects", []), drop=frozenset({"uuid", "justify"}))
            else:
                fallback_fields_checked += 1
                if distance(point(pa), point(pb)) > position_mm + epsilon_mm or angle_distance(angle(pa), angle(pb)) > angle_deg:
                    layout.append(issue("property_position", f"{a.ref}.{name}: text position/orientation differs", reference_position_mm=point(pa), candidate_position_mm=point(pb), basis="conservative AST fallback; plotted text could not be assigned"))
                style_a = canonical(child(pa, "effects", []))
                style_b = canonical(child(pb, "effects", []))
            if style_a != style_b:
                layout.append(issue("property_style", f"{a.ref}.{name}: font, alignment or styling differs"))
            if value(pa, "show_name", "no") != value(pb, "show_name", "no"):
                layout.append(issue("property_name_visibility", f"{a.ref}.{name}: property-name display differs"))
    return {
        "passed": not semantic, "issues": semantic,
        "reference_counts": reference.counts, "candidate_counts": candidate.counts,
        "matched_instances": len(matches), "missing_instances": len(missing), "extra_instances": len(extra),
        "native_symbol_recall": len(matches) / len(reference.symbols) if reference.symbols else 1.0,
        "visible_properties_checked": property_count,
    }, {"passed": not layout, "issues": layout, "coordinate_alignment": "none; fixed sheet coordinates in mm", "maximum_symbol_position_error_mm": max(position_errors, default=0.0), "median_symbol_position_error_mm": float(np.median(position_errors)) if position_errors else 0.0, "rendered_fields_checked": rendered_fields_checked, "fallback_fields_checked": fallback_fields_checked, "field_evidence": field_evidence, "representation_differences": representations}


def _sample_segments(segments, step_mm):
    points = []
    for a, b in segments:
        n = max(1, math.ceil(distance(a, b) / step_mm))
        points.append(np.linspace(a, b, n + 1))
    return np.concatenate(points) if points else np.empty((0, 2))


def _directed_path_error(source, target, tolerance_mm):
    if not source:
        return {"maximum_mm": 0.0, "coverage": 1.0, "samples": 0, "squared_soft_error_sum": 0.0}
    points = _sample_segments(source, min(0.1, tolerance_mm / 2))
    if len(points) > 2_000_000:
        raise ValueError("Wire geometry exceeds evaluator resource limit")
    if not target:
        return {"maximum_mm": None, "coverage": 0.0, "samples": len(points), "squared_soft_error_sum": float(len(points))}
    a, b = np.asarray([p[0] for p in target]), np.asarray([p[1] for p in target])
    vector = b - a
    length2 = np.sum(vector * vector, axis=1)
    maximum, matched, squared_soft_error = 0.0, 0, 0.0
    # Bound memory independently of schematic complexity.
    batch_size = max(1, min(1024, 1_000_000 // len(target)))
    for start in range(0, len(points), batch_size):
        batch = points[start:start + batch_size]
        relative = batch[:, None, :] - a
        t = np.clip(np.sum(relative * vector, axis=2) / np.maximum(length2, 1e-20), 0, 1)
        d = np.sqrt(np.min(np.sum((relative - t[:, :, None] * vector) ** 2, axis=2), axis=1))
        maximum = max(maximum, float(d.max()))
        matched += int(np.count_nonzero(d <= tolerance_mm + 1e-9))
        badness=1-np.exp(-(np.maximum(0,d-tolerance_mm)/tolerance_mm)**2)
        squared_soft_error+=float(np.sum(badness**2))
    return {"maximum_mm": maximum, "coverage": matched / len(points), "samples": len(points), "squared_soft_error_sum": squared_soft_error}


def compare_graphics(reference: Document, candidate: Document, tolerance_mm: float):
    issues, metrics = [], {}
    for kind in ("wire", "bus"):
        a, b = reference.segments(kind), candidate.segments(kind)
        recall = _directed_path_error(a, b, tolerance_mm)
        precision = _directed_path_error(b, a, tolerance_mm)
        metrics[kind] = {"reference_segments": len(a), "candidate_segments": len(b), "reference_to_candidate": recall, "candidate_to_reference": precision}
        if recall["coverage"] < 1 or precision["coverage"] < 1:
            issues.append(issue("wire_path" if kind == "wire" else "bus_path", f"{kind}: drawn paths differ beyond {tolerance_mm} mm", **metrics[kind]))
        styles_a = {repr(canonical(child(n, "stroke", []))) for n in reference.objects.get(kind, [])}
        styles_b = {repr(canonical(child(n, "stroke", []))) for n in candidate.objects.get(kind, [])}
        if styles_a != styles_b:
            issues.append(issue("line_style", f"{kind}: stroke styles differ"))
    located = {"label", "global_label", "hierarchical_label", "text", "text_box", "junction", "no_connect", "image"}
    tags = reference.objects.keys() | candidate.objects.keys()
    for tag in sorted(tags - {"wire", "bus"}):
        a, b = reference.objects.get(tag, []), candidate.objects.get(tag, [])
        if tag not in located or any(child(n, "at") is None for n in a + b):
            # Unknown native object types are checked conservatively, never skipped.
            if Counter(map(canonical, a)) != Counter(map(canonical, b)):
                issues.append(issue("native_graphic", f"{tag}: native geometry/content differs", reference_count=len(a), candidate_count=len(b)))
            continue
        keys = {repr(canonical(n, drop=frozenset({"uuid", "at"}))) for n in a + b}
        for key in sorted(keys):
            left = [n for n in a if repr(canonical(n, drop=frozenset({"uuid", "at"}))) == key]
            right = [n for n in b if repr(canonical(n, drop=frozenset({"uuid", "at"}))) == key]
            if len(left) != len(right):
                issues.append(issue("native_object_content", f"{tag}: content/style or object count differs", reference_count=len(left), candidate_count=len(right)))
            for i, j in assignment([[distance(point(x), point(y)) for y in right] for x in left]):
                x, y = left[i], right[j]
                if distance(point(x), point(y)) > tolerance_mm or angle_distance(angle(x), angle(y)) > 0.1:
                    issues.append(issue("native_object_position", f"{tag}: position/orientation differs", reference_position_mm=point(x), candidate_position_mm=point(y)))
    return {"passed": not issues, "issues": issues, "path_tolerance_mm": tolerance_mm, "paths": metrics}


class NetlistEndpointError(ValueError):
    """An exported, scored endpoint cannot belong to two distinct nets."""

    def __init__(self, endpoints):
        self.endpoints = endpoints
        self.role = None
        super().__init__('An endpoint appears on multiple exported nets: ' + ', '.join(endpoints))


def read_netlist(path: Path, document: Document, *, endpoint_aliases=None, named_net_allowlist=None):
    root = ET.parse(path).getroot()
    if root.tag != "export" or root.find("nets") is None:
        raise ValueError("Invalid KiCad XML netlist")
    nets, named, seen = [], {}, set()
    for net in root.findall("./nets/net"):
        raw_endpoints = {(n.attrib["ref"], n.attrib["pin"]) for n in net.findall("node")}
        endpoints = frozenset(raw_endpoints if endpoint_aliases is None else (endpoint_aliases[e] for e in raw_endpoints if e in endpoint_aliases))
        if seen & endpoints:
            raise NetlistEndpointError(endpoint_names(seen & endpoints))
        seen |= endpoints
        if endpoints:
            nets.append(endpoints)
        name = net.attrib.get("name", "")
        if name and endpoints and not name.startswith(("Net-(", "unconnected-(")) and (named_net_allowlist is None or name in named_net_allowlist):
            if name in named:
                raise ValueError(f"Duplicate exported named net {name}")
            named[name] = endpoints
    expected = {(s.ref, pin) for s in document.symbols if not s.ref.startswith("#") for pin in s.pin_numbers}
    if endpoint_aliases is not None:
        expected = {endpoint_aliases[e] for e in expected if e in endpoint_aliases}
    missing = expected - seen
    # Missing exporter endpoints are reported, rather than silently discarded.
    nets.extend(frozenset({endpoint}) for endpoint in missing)
    return nets, named, missing, root.findtext("./design/tool", "")


def _choose2(size):
    return size * (size - 1) // 2


def endpoint_names(net):
    return [f"{ref}.{pin}" for ref, pin in sorted(net)]


def endpoint_multiplicity(document, aliases=None):
    from .observable import components, ports
    counts=Counter()
    for group in components(document).values():
        for p in ports(group,include_hidden=True).values():
            key=(group[0].ref,p['number'])
            if aliases is None or key in aliases:
                counts[key if aliases is None else aliases[key]]+=1
    return counts


def read_candidate_netlist(path: Path, document: Document, *, endpoint_aliases=None, named_net_allowlist=None, reference_multiplicity=None):
    """Keep ambiguous candidate occurrences as unmatched endpoints, not errors.

    XML ref/pin identities cannot distinguish duplicate CAD occurrences. Never
    choose a favorable network or merge networks to resolve that ambiguity.
    """
    from .observable import components, ports
    root=ET.parse(path).getroot()
    if root.tag!='export' or root.find('nets') is None:
        raise ValueError('Invalid KiCad XML netlist')
    raw_nets=root.findall('./nets/net')
    counts=Counter()
    for group in components(document).values():
        counts.update((group[0].ref,p['number']) for p in ports(group,include_hidden=True).values())
    memberships=defaultdict(set)
    nodes_by_key=Counter()
    for i,net in enumerate(raw_nets):
        for n in net.findall('node'):
            key=(n.attrib['ref'],n.attrib['pin'])
            if endpoint_aliases is not None and key not in endpoint_aliases:continue
            memberships[key].add(i);nodes_by_key[key]+=1
    admitted=lambda e:endpoint_aliases is None or e in endpoint_aliases
    reference_multiplicity=reference_multiplicity or {}
    canonical=lambda e:e if endpoint_aliases is None else endpoint_aliases[e]
    ambiguous={e for e,c in counts.items() if admitted(e) and c>max(1,reference_multiplicity.get(canonical(e),1))} | {e for e,nets in memberships.items() if len(nets)>1}
    issues=[]
    if ambiguous:
        issues.append(issue('ambiguous_candidate_endpoints','Candidate endpoint identities are repeated or occur on multiple exported nets',
                            endpoints=endpoint_names(ambiguous),occurrences=[{'endpoint':endpoint_names([e])[0],'cad_occurrences':counts[e],
                            'exported_occurrences':nodes_by_key[e],'net_count':len(memberships[e])} for e in sorted(ambiguous)],
                            scoring='Every ambiguous occurrence is unmatched; no network assignment is guessed'))
    nets,named,seen=[],{},set()
    allocated=Counter()
    def convert(key):
        if key not in ambiguous:return key if endpoint_aliases is None else endpoint_aliases[key]
        allocated[key]+=1
        return ('@ambiguous:'+key[0],key[1]+'@occurrence:'+str(allocated[key]))
    for net in raw_nets:
        endpoints=set()
        for n in net.findall('node'):
            key=(n.attrib['ref'],n.attrib['pin'])
            if admitted(key):endpoints.add(convert(key))
        endpoints=frozenset(endpoints)
        if endpoints:nets.append(endpoints);seen.update(endpoints)
        name=net.attrib.get('name','')
        if name and endpoints and not name.startswith(('Net-(','unconnected-(')) and (named_net_allowlist is None or name in named_net_allowlist):
            if name in named:
                issues.append(issue('duplicate_named_net',f'Candidate exports more than one net named {name}'))
                named[name]=named[name]|endpoints
            else:named[name]=endpoints
    # Exporters may coalesce identical ref/pin rows. Retain at least as many
    # unmatched endpoints as the actual CAD contains, including overlaid copies.
    for key in sorted(ambiguous):
        while allocated[key]<counts[key]:
            endpoint=convert(key);nets.append(frozenset({endpoint}));seen.add(endpoint)
    expected={(s.ref,p) for s in document.symbols if not s.ref.startswith('#') for p in s.pin_numbers}
    expected={e if endpoint_aliases is None else endpoint_aliases[e] for e in expected if e not in ambiguous and admitted(e)}
    missing=expected-seen
    nets.extend(frozenset({e}) for e in missing)
    return nets,named,missing,root.findtext('./design/tool',''),issues


def compare_topology(reference_path: Path, candidate_path: Path, reference: Document, candidate: Document, *, reference_aliases=None, candidate_aliases=None, named_net_allowlist=None):
    try:
        a, names_a, missing_a, tool_a = read_netlist(reference_path, reference, endpoint_aliases=reference_aliases, named_net_allowlist=named_net_allowlist)
    except NetlistEndpointError as exc:
        exc.role = 'reference'
        raise
    b, names_b, missing_b, tool_b, candidate_issues = read_candidate_netlist(candidate_path, candidate, endpoint_aliases=candidate_aliases, named_net_allowlist=named_net_allowlist,reference_multiplicity=endpoint_multiplicity(reference,reference_aliases))
    set_a, set_b = set(a), set(b)
    index_a = {pin: i for i, net in enumerate(a) for pin in net}
    index_b = {pin: i for i, net in enumerate(b) for pin in net}
    overlap = Counter((index_a[pin], index_b[pin]) for pin in index_a.keys() & index_b.keys())
    true_positive = sum(_choose2(n) for n in overlap.values())
    count_a, count_b = sum(map(lambda n: _choose2(len(n)), a)), sum(map(lambda n: _choose2(len(n)), b))
    precision = true_positive / count_b if count_b else 1.0
    recall = true_positive / count_a if count_a else 1.0
    f1 = 2 * true_positive / (count_a + count_b) if count_a + count_b else 1.0
    merges = sum(len({index_a[p] for p in net if p in index_a}) > 1 for net in b)
    splits = sum(len({index_b[p] for p in net if p in index_b}) > 1 for net in a)
    issues = list(candidate_issues)
    inventory_f1=2*len(index_a.keys() & index_b.keys())/(len(index_a)+len(index_b)) if index_a or index_b else 1.0
    if set_a != set_b:
        issues.append(issue("net_partition", "Pin-to-net partition differs", missing_nets=[endpoint_names(n) for n in sorted(set_a - set_b, key=lambda n: sorted(n))], unexpected_nets=[endpoint_names(n) for n in sorted(set_b - set_a, key=lambda n: sorted(n))]))
    if names_a != names_b:
        issues.append(issue("named_nets", "Explicit net names or their pin membership differ", reference={k: endpoint_names(v) for k, v in names_a.items()}, candidate={k: endpoint_names(v) for k, v in names_b.items()}))
    if missing_a or missing_b:
        issues.append(issue("unexported_pins", "Native pin endpoints missing from exported netlist", reference=endpoint_names(missing_a), candidate=endpoint_names(missing_b)))
    return {"passed": not issues, "issues": issues, "exact_partition_match": set_a == set_b, "reference_nets": len(a), "candidate_nets": len(b), "exact_net_recall": len(set_a & set_b) / len(set_a) if set_a else 1.0, "exact_net_precision": len(set_a & set_b) / len(set_b) if set_b else 1.0, "pair_precision": precision, "pair_recall": recall, "pair_f1": f1, "endpoint_inventory_f1":inventory_f1,"quality":f1*inventory_f1,"reference_endpoint_count":len(index_a),"candidate_endpoint_count":len(index_b),"false_connected_pairs": count_b - true_positive, "missing_connected_pairs": count_a - true_positive, "merged_candidate_nets": merges, "split_reference_nets": splits, "missing_endpoints": endpoint_names(index_a.keys() - index_b.keys()), "extra_endpoints": endpoint_names(index_b.keys() - index_a.keys()), "export_tools": {"reference": tool_a, "candidate": tool_b}}
