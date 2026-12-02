"""Small strict S-expression reader; quoted strings remain distinguishable."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation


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


def dumps(node) -> str:
    if isinstance(node, list):
        return "(" + " ".join(dumps(item) for item in node) + ")"
    return str(node) if isinstance(node, Atom) else json.dumps(node, ensure_ascii=False)


def children(node: list, tag: str) -> list[list]:
    return [item for item in node[1:] if isinstance(item, list) and item and item[0] == tag]


def child(node: list, tag: str, default=None):
    return next(iter(children(node, tag)), default)


def value(node: list, tag: str, default=""):
    item = child(node, tag)
    return item[1] if item and len(item) > 1 else default


def canonical(node, *, drop: frozenset[str] = frozenset({"uuid", "tstamp"})):
    """Ignore IDs and sibling serialization order, retaining point-list order."""
    if not isinstance(node, list):
        if isinstance(node, Atom):
            try:
                num = Decimal(node)
                if num.is_finite():
                    return ("number", str(num.normalize()))
            except InvalidOperation:
                pass
            return ("atom", str(node))
        return ("string", str(node))
    if not node:
        return ()
    scalars, nested = [], []
    for item in node[1:]:
        if isinstance(item, list):
            if item and item[0] not in drop:
                nested.append(canonical(item, drop=drop))
        else:
            scalars.append(canonical(item, drop=drop))
    if node[0] not in {"pts", "data"}:
        nested.sort(key=repr)
    return (str(node[0]), tuple(scalars), tuple(nested))


def unit_style(name: str) -> tuple[int, int] | None:
    match = re.search(r"_(\d+)_(\d+)$", name)
    return (int(match[1]), int(match[2])) if match else None
