"""Image-observable component/terminal checks, independent of library metadata."""

from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np

from .compare import assignment, distance, issue
from .document import Document, hidden, placed_pin_geometry, visible_property
from .sexpr import child, children, unit_style, value
from .similarity import visually_equivalent_identifier


def components(document: Document):
    result = defaultdict(list)
    for symbol in document.symbols:
        if not symbol.ref.startswith("#") and not symbol.power:
            result[symbol.component_id or symbol.ref].append(symbol)
    return dict(result)


def drawn_reference(group):
    return any(visible_property(s.properties.get("Reference")) for s in group)


def ports(group, *, include_hidden=False):
    result = {}
    occupied = {str(value(pin,'number')) for s in group for pin in s.pins}
    for symbol in group:
        occurrences = Counter()
        for pin in symbol.pins:
            if hidden(pin) and not include_hidden:
                continue
            number = str(value(pin, "number"))
            name = str(value(pin, "name"))
            occurrence = occurrences[number]
            occurrences[number] += 1
            key = number if occurrence == 0 else f'@pin-occurrence:{number}:{occurrence + 1}'
            while occurrence and key in occupied:
                key = '@' + key
            port = result.setdefault(key, {"number": number, "name": name, "positions": [], "number_visible": False, "name_visible": False})
            position = placed_pin_geometry(symbol, pin)[0]
            if position not in port["positions"]:
                port["positions"].append(position)
            port["number_visible"] |= bool(number) and not hidden(child(symbol.definition, "pin_numbers", ["pin_numbers"]))
            port["name_visible"] |= bool(name and name != "~" and not hidden(child(symbol.definition, "pin_names", ["pin_names"])))
    return result


def anchor(group):
    points = [p for port in ports(group).values() for p in port["positions"]]
    return np.mean(points, axis=0) if points else np.mean([s.at for s in group], axis=0)


def match_components(reference: Document, candidate: Document):
    a, b = components(reference), components(candidate)
    pairs = []
    # Match repeated visible references one-to-one by geometry, without looking
    # at the netlist. Keep all remaining occurrences as extras.
    visible_refs = sorted({g[0].ref for g in a.values() if drawn_reference(g)})
    for ref in visible_refs:
        left = sorted(k for k,g in a.items() if g[0].ref == ref and drawn_reference(g))
        right = sorted(k for k,g in b.items() if g[0].ref == ref)
        for i,j in assignment([[distance(anchor(a[x]),anchor(b[y])) for y in right] for x in left]):
            pairs.append((left[i],right[j]))
    used_a, used_b = {x for x, _ in pairs}, {y for _, y in pairs}
    anonymous = [ref for ref in a if ref not in used_a and not drawn_reference(a[ref])]
    candidates = [ref for ref in b if ref not in used_b]
    for i, j in assignment([[distance(anchor(a[x]), anchor(b[y])) for y in candidates] for x in anonymous]):
        pairs.append((anonymous[i], candidates[j]))
    used_a, used_b = {x for x, _ in pairs}, {y for _, y in pairs}
    return a, b, pairs, sorted(a.keys() - used_a), sorted(b.keys() - used_b)


def estimate_observable_registration(reference: Document, candidate: Document, enabled=True):
    a, b, pairs, _, _ = match_components(reference, candidate)
    transform = {"scale": 1.0, "translation_mm": [0.0, 0.0], "rotation_degrees": 0.0, "method": "identity", "anchor_count": len(pairs), "applied": False}
    if not enabled or not pairs:
        return transform
    aa, bb = np.asarray([anchor(a[x]) for x, _ in pairs]), np.asarray([anchor(b[y]) for _, y in pairs])
    ratios = []
    indices = np.linspace(0, len(pairs) - 1, min(256, len(pairs)), dtype=int)
    for ii, i in enumerate(indices):
        for j in indices[:ii]:
            da, db = np.linalg.norm(aa[i] - aa[j]), np.linalg.norm(bb[i] - bb[j])
            if min(da, db) > 1e-3:
                ratios.append(float(da / db))
    scale = float(np.median(ratios)) if ratios else 1.0
    if not 0.25 <= scale <= 4:
        transform["reason"] = "Estimated scale outside allowed range"
        return transform
    translation = np.median(aa - scale * bb, axis=0)
    if abs(scale - 1) < 1e-10:
        scale = 1.0
    translation[np.abs(translation) < 1e-10] = 0
    residual = np.linalg.norm(aa - (scale * bb + translation), axis=1)
    transform.update(scale=scale, translation_mm=translation.tolist(), method="visible component port-centroid median uniform scale/translation; unit grouping ignored", applied=True, median_anchor_error_mm=float(np.median(residual)), maximum_anchor_error_mm=float(residual.max()))
    return transform


def visible_body_texts(symbol):
    result = []
    for body in children(symbol.definition, "symbol"):
        us = unit_style(str(body[1]))
        if us and us[0] in (0, symbol.unit) and us[1] in (0, symbol.style):
            result.extend(str(n[1]) for n in children(body, "text") if not hidden(n))
    return result


def visible_component_text(group):
    result = set()
    for symbol in group:
        result.update(str(p[2]) for p in symbol.properties.values() if visible_property(p))
        result.update(visible_body_texts(symbol))
        for pin in symbol.pins:
            if not hidden(pin) and not hidden(child(symbol.definition, "pin_names", ["pin_names"])):
                result.add(str(value(pin, "name")))
    return result


def _port_error(a, b):
    return max(max(min(distance(p, q) for q in b["positions"]) for p in a["positions"]), max(min(distance(q, p) for p in a["positions"]) for q in b["positions"]))


def compare_observable(reference: Document, candidate: Document, tolerance_mm: float, allow_identifier_variants=True):
    a, b, pairs, missing, extra = match_components(reference, candidate)
    problems, geometry, accepted, correspondence = [], [], [], []
    aliases_a, aliases_b = {}, {}
    errors = []
    candidate_refs = Counter(g[0].ref for g in b.values() if drawn_reference(g))
    for ref,count in candidate_refs.items():
        expected=sum(g[0].ref==ref for g in a.values())
        if count > max(1,expected):
            problems.append(issue('duplicate_component',f'{ref}: repeated component identity',reference_count=expected,candidate_count=count))
    # Never collapse duplicate pin definitions within a placed unit. Shared
    # pins drawn on distinct units retain the established multiunit behavior.
    for key,group in b.items():
        reference_group=next((a[x] for x,y in pairs if y==key),[])
        expected=Counter(p['number'] for p in ports(reference_group).values())
        actual=Counter(p['number'] for p in ports(group).values())
        for number,count in actual.items():
            if count > max(1,expected[number]):
                problems.append(issue('duplicate_pin',f'{group[0].ref}.{number}: repeated drawn pin identity',reference_count=expected[number],candidate_count=count))
    for ref in missing:
        problems.append(issue("missing_component", f"Missing observable component {ref}"))
    for ref in extra:
        problems.append(issue("extra_component", f"Unexpected component occurrence of {b[ref][0].ref}",candidate_component_id=ref))
    values_checked = 0
    for ref_a, ref_b in pairs:
        ga, gb = a[ref_a], b[ref_b]
        candidate_text = visible_component_text(gb)
        if drawn_reference(ga) and ref_a not in candidate_text:
            problems.append(issue("visible_reference", f"{ref_a}: image-visible reference is not drawn in candidate"))
        expected_values = {s.value for s in ga if visible_property(s.properties.get("Value")) and s.value.strip() not in {"", "~"}}
        for text in sorted(expected_values):
            values_checked += 1
            if text in candidate_text:
                continue
            equivalent = next((t for t in candidate_text if allow_identifier_variants and visually_equivalent_identifier(text, t)), None)
            if equivalent is not None:
                accepted.append({"code": "accepted_identifier_variant", "message": f"{ref_a}: {text} / {equivalent}", "acceptance_reason": "限定字母标识符 O/0 视觉歧义", "gates_acceptance": False})
            else:
                problems.append(issue("visible_value", f"{ref_a}: image-visible value/part text differs", reference=text, candidate=sorted(candidate_text)))
        pa, pb = ports(ga), ports(gb)
        remaining = set(pb)
        pin_pairs = []
        for number, p in sorted(pa.items()):
            if p["number_visible"]:
                choices = [n for n in remaining if pb[n]['number'] == p['number']]
                basis, canonical = "visible pin number", number
            elif p["name_visible"]:
                choices = [n for n in remaining if pb[n]["name"] == p["name"]]
                # Names can be drawn as custom fields instead of pin metadata.
                if not choices and p["name"] in candidate_text:
                    choices = sorted(remaining)
                basis, canonical = "visible pin name", "name:" + p["name"]
            else:
                continue
            if choices:
                chosen = min(choices, key=lambda n: _port_error(p, pb[n]))
                remaining.remove(chosen)
                pin_pairs.append((number, chosen, canonical, basis))
            else:
                problems.append(issue("missing_visible_pin", f"{ref_a}: missing image-visible pin identity", number=number if p["number_visible"] else None, name=p["name"] if p["name_visible"] else None))
        anonymous = [n for n, p in pa.items() if not p["number_visible"] and not p["name_visible"]]
        candidates = sorted(remaining)
        for i, j in assignment([[_port_error(pa[x], pb[y]) for y in candidates] for x in anonymous]):
            n, m = anonymous[i], candidates[j]
            remaining.remove(m)
            pin_pairs.append((n, m, "@port:" + str(i + 1), "unlabelled drawn terminal geometry; hidden IDs ignored"))
        paired = {n for n, _, _, _ in pin_pairs}
        for n in pa:
            if n not in paired:
                canonical = pa[n]["number"] if pa[n]["number_visible"] else "@missing:" + n
                aliases_a[(ga[0].ref, pa[n]['number'])] = (ref_a, canonical)
                if not pa[n]["number_visible"] and not pa[n]["name_visible"]:
                    problems.append(issue("missing_visible_pin", f"{ref_a}: missing drawn terminal", reference_positions_mm=pa[n]["positions"]))
        for n in remaining:
            aliases_b[(gb[0].ref, pb[n]['number'])] = (ref_a, "@extra:" + n)
            problems.append(issue("extra_visible_pin", f"{ref_a}: extra drawn terminal", candidate_positions_mm=pb[n]["positions"]))
        for n, m, canonical, basis in pin_pairs:
            aliases_a[(ga[0].ref, pa[n]['number'])] = (ref_a, canonical)
            aliases_b[(gb[0].ref, pb[m]['number'])] = (ref_a, canonical)
            error = _port_error(pa[n], pb[m])
            errors.append(error)
            correspondence.append({"reference_ref": ref_a, "candidate_ref": ref_b, "reference_pin": n, "candidate_pin": m, "canonical_pin": canonical, "basis": basis, "maximum_position_error_mm": error})
            if error > tolerance_mm + 1e-6:
                geometry.append(issue("electrical_terminal_position", f"{ref_a}.{canonical}: drawn terminal exceeds {tolerance_mm} mm", maximum_error_mm=error, reference_positions_mm=pa[n]["positions"], candidate_positions_mm=pb[m]["positions"]))
    for ref in missing:
        for n, p in ports(a[ref]).items():
            aliases_a[(a[ref][0].ref, p['number'])] = (ref, n if p["number_visible"] else "@port:" + n)
    for ref in extra:
        for n,p in ports(b[ref]).items():
            aliases_b[(b[ref][0].ref, p['number'])] = (ref, "@extra:" + n)
    native = {"passed": not problems, "issues": problems, "accepted_differences": accepted, "reference_counts": reference.counts, "candidate_counts": candidate.counts, "reference_components": len(a), "candidate_components": len(b), "matched_components": len(pairs), "missing_components": missing, "extra_components": extra, "visible_values_checked": values_checked, "pin_correspondence": correspondence, "unobservable_metadata_scored": False, "unit_organization_scored": False}
    layout = {"passed": not geometry, "issues": geometry, "maximum_electrical_terminal_error_mm": max(errors, default=0.0), "tolerance_mm": tolerance_mm, "non_electrical_positions_scored": False, "coordinate_alignment": "one global uniform scale and translation; actual drawn terminals only"}
    return native, layout, aliases_a, aliases_b


def visible_network_names(document):
    names = set()
    for tag in ("label", "global_label", "hierarchical_label"):
        for node in document.objects.get(tag, []):
            if not hidden(node):
                names.update({str(node[1]), "/" + str(node[1])})
    for symbol in document.symbols:
        if symbol.power and visible_property(symbol.properties.get("Value")):
            names.add(symbol.value)
    return names
