"""Continuous content-only scoring of observable noncritical text."""

from collections import Counter
from difflib import SequenceMatcher
import re
import unicodedata

from .compare import assignment
from .document import hidden, visible_property
from .observable import match_components, ports, visible_body_texts


def normalize(text):
    text = unicodedata.normalize("NFKC", str(text)).replace("–", "-").replace("—", "-")
    # Formatting markup and line/object boundaries are not textual content.
    text = re.sub(r"[_^]\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"~\{([^{}]*)\}", r"~\1", text)
    return text


def annotation_tokens(document, excluded_values=None):
    chunks = []
    for tag in ("text", "text_box", "label", "global_label", "hierarchical_label"):
        chunks.extend(str(n[1]) for n in document.objects.get(tag, []) if len(n) > 1 and isinstance(n[1], str) and not hidden(n))
    component_chunks = {}
    for symbol in document.symbols:
        key=symbol.component_id or symbol.ref
        excluded = (excluded_values or {}).get(key, {symbol.ref}) | {symbol.ref}
        visible = component_chunks.setdefault(key, set())
        visible.update(str(p[2]) for p in symbol.properties.values() if visible_property(p) and str(p[2]) not in excluded)
        visible.update(t for t in visible_body_texts(symbol) if t not in {"+", "-", "−"} and t not in excluded)
        # A visible pin name drawn as a custom attribute must have the same
        # content inventory as a name drawn through the library pin mechanism.
        if not hidden(next((n for n in symbol.definition if isinstance(n, list) and n and n[0] == "pin_names"), ["pin_names"])):
            for pin in symbol.pins:
                if not hidden(pin):
                    name = next((n[1] for n in pin if isinstance(n, list) and n and n[0] == "name"), "")
                    if name and name != "~" and str(name) not in excluded: visible.add(str(name))
    # Repeated properties on different units of one physical component do not
    # gain or lose weight when those units are regrouped in the native file.
    chunks.extend(t for texts in component_chunks.values() for t in sorted(texts))
    return Counter(token for chunk in chunks for token in re.findall(r"[^\W_]+(?:_[^\W_]+)*|[^\s\w]", normalize(chunk), flags=re.UNICODE))


def compare_annotations(reference, candidate):
    groups_a, groups_b, pairs, _, _ = match_components(reference, candidate)
    excluded_a, excluded_b = {}, {}
    for ref_a, ref_b in pairs:
        values = {s.value for s in groups_a[ref_a] + groups_b[ref_b] if visible_property(s.properties.get("Value"))}
        # Pin numbers may be drawn by the pin mechanism or by custom text.
        # Their identity is already checked by the native/terminal checks;
        # changing the drawing mechanism must not add annotation characters.
        values.update(p["number"] for group in (groups_a[ref_a], groups_b[ref_b]) for p in ports(group).values() if p["number_visible"])
        # Field names, repeated unit properties and the mechanism used to draw
        # the value are metadata. The native check scores this core content.
        excluded_a[ref_a] = values | {ref_a}
        excluded_b[ref_b] = values | {ref_b}
    a, b = annotation_tokens(reference, excluded_a), annotation_tokens(candidate, excluded_b)
    exact = a & b
    exact_characters = sum(len(t) * count for t, count in exact.items())
    aa, bb = list((a - exact).elements()), list((b - exact).elements())
    def shared(x, y):
        # Use a symmetric score; SequenceMatcher alone can have tie asymmetry.
        return min(sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks()), sum(m.size for m in SequenceMatcher(None, y, x, autojunk=False).get_matching_blocks()))
    matches = [[shared(x, y) for y in bb] for x in aa]
    correspondence, fuzzy = [], 0
    for i, j in assignment([[-float(n) for n in row] for row in matches]):
        count = matches[i][j]
        fuzzy += count
        correspondence.append({"reference": aa[i], "candidate": bb[j], "matched_characters": count})
    size_a, size_b = sum(len(t) * n for t, n in a.items()), sum(len(t) * n for t, n in b.items())
    matched = exact_characters + fuzzy
    precision = matched / size_b if size_b else float(not size_a)
    recall = matched / size_a if size_a else float(not size_b)
    f1 = 2 * matched / (size_a + size_b) if size_a + size_b else 1.0
    return {"passed": True, "issues": [], "score": f1, "precision": precision, "recall": recall, "character_f1": f1, "reference_characters": size_a, "candidate_characters": size_b, "exact_matched_characters": exact_characters, "fuzzy_matched_characters": fuzzy, "reference_unmatched_tokens": dict(a - exact), "candidate_unmatched_tokens": dict(b - exact), "token_correspondence": correspondence, "scoring": "continuous content-only character overlap after optimal token assignment; object/line order and position ignored", "gates_acceptance": False, "non_electrical_positions_scored": False}
