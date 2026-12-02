"""Read KiCad geometry. Adapted from schematic_agent.evaluation.sexpr."""

from __future__ import annotations

import re


class Atom(str):
    pass


def loads(text: str) -> list:
    stack: list[list] = []
    roots: list = []
    i = 0
    while i < len(text):
        c = text[i]
        if c.isspace() or c == "\ufeff":
            i += 1
        elif c == ";":
            end = text.find("\n", i)
            i = len(text) if end < 0 else end + 1
        elif c == "(":
            node: list = []
            (stack[-1] if stack else roots).append(node)
            stack.append(node)
            i += 1
        elif c == ")":
            if not stack:
                raise ValueError("Unexpected closing parenthesis")
            stack.pop()
            i += 1
        elif c == '"':
            i += 1
            chars: list[str] = []
            while i < len(text) and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                    if i >= len(text):
                        raise ValueError("Unterminated escape")
                    chars.append({"n": "\n", "r": "\r", "t": "\t"}.get(text[i], text[i]))
                else:
                    chars.append(text[i])
                i += 1
            if i >= len(text):
                raise ValueError("Unterminated quoted string")
            (stack[-1] if stack else roots).append("".join(chars))
            i += 1
        else:
            end = i
            while end < len(text) and not text[end].isspace() and text[end] not in '();"':
                end += 1
            if end == i:
                raise ValueError(f"Unexpected token at offset {i}")
            (stack[-1] if stack else roots).append(Atom(text[i:end]))
            i = end
    if stack or len(roots) != 1 or not isinstance(roots[0], list):
        raise ValueError("Expected one complete S-expression")
    return roots[0]


def children(node: list, tag: str) -> list[list]:
    return [item for item in node[1:] if isinstance(item, list) and item and item[0] == tag]


def child(node: list, tag: str, default=None):
    return next(iter(children(node, tag)), default)


def value(node: list, tag: str, default=""):
    item = child(node, tag)
    return item[1] if item and len(item) > 1 else default


def embedded_symbol_name(instance):
    """The cached definition can have a name distinct from the library ID."""
    return value(instance, "lib_name") or value(instance, "lib_id")


def unit_style(name: str) -> tuple[int, int] | None:
    match = re.search(r"_(\d+)_(\d+)$", name)
    return (int(match[1]), int(match[2])) if match else None


def page_contents(path, project_dir, seen, ancestry=()):
    """Read each native sheet once. Yield unreadable pages with a diagnostic."""
    if path in ancestry:
        yield path, None, f"Cyclic child sheet reference: {path}"
        return
    if path in seen:
        return
    seen.add(path)
    try:
        root = loads(path.read_text(encoding="utf-8-sig"))
        if not root or root[0] != "kicad_sch":
            raise ValueError("Expected a kicad_sch document")
    except (OSError, ValueError) as exc:
        yield path, None, str(exc)
        return
    yield path, root, None
    for sheet in children(root, "sheet"):
        filename = next((p[2] for p in children(sheet, "property")
                         if len(p) > 2 and p[1].lower().replace(" ", "") == "sheetfile"), "")
        if not filename:
            yield path, None, "Child sheet has no filename"
            continue
        filename = filename.replace("${KIPRJMOD}", str(project_dir))
        if "$" in filename:
            yield path, None, f"Unresolved variable in child sheet filename {filename}"
            continue
        yield from page_contents((path.parent / filename).resolve(), project_dir, seen, (*ancestry, path))
