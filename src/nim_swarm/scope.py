"""nim_swarm.scope — write_scope pattern semantics.

`*`, `?`, `[...]` match within one path segment; a `**` segment matches zero or more
segments; a pattern without glob characters matches that path or anything below it.
"""

from __future__ import annotations

import fnmatch
from functools import lru_cache

GLOB_CHARS = set("*?[")


def normalize_rel(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def _has_glob(seg: str) -> bool:
    return any(c in GLOB_CHARS for c in seg)


def _segments(p: str) -> tuple[str, ...]:
    return tuple(s for s in normalize_rel(p).split("/") if s)


def _expand(pattern: str) -> list[tuple[str, ...]]:
    """A glob-free pattern also covers everything below it."""
    segs = _segments(pattern)
    if not segs:
        return []
    if any(_has_glob(s) for s in segs):
        return [segs]
    return [segs, segs + ("**",)]


@lru_cache(maxsize=4096)
def _match(path: tuple[str, ...], pat: tuple[str, ...]) -> bool:
    if not pat:
        return not path
    if pat[0] == "**":
        return _match(path, pat[1:]) or (bool(path) and _match(path[1:], pat))
    if not path:
        return False
    return fnmatch.fnmatchcase(path[0], pat[0]) and _match(path[1:], pat[1:])


def path_matches_pattern(rel_path: str, pattern: str) -> bool:
    path = _segments(rel_path)
    return any(_match(path, p) for p in _expand(pattern))


@lru_cache(maxsize=4096)
def _intersect(p: tuple[str, ...], q: tuple[str, ...]) -> bool:
    if not p and not q:
        return True
    if p and p[0] == "**":
        return _intersect(p[1:], q) or (bool(q) and _intersect(p, q[1:]))
    if q and q[0] == "**":
        return _intersect(p, q[1:]) or (bool(p) and _intersect(p[1:], q))
    if not p or not q:
        return False
    a, b = p[0], q[0]
    if _has_glob(a) and _has_glob(b):
        seg_ok = True  # conservative: assume two glob segments can match a common name
    elif _has_glob(a):
        seg_ok = fnmatch.fnmatchcase(b, a)
    elif _has_glob(b):
        seg_ok = fnmatch.fnmatchcase(a, b)
    else:
        seg_ok = a == b
    return seg_ok and _intersect(p[1:], q[1:])


def scopes_overlap(scope_a: list[str], scope_b: list[str]) -> list[tuple[str, str]]:
    overlaps: list[tuple[str, str]] = []
    for a in scope_a:
        for b in scope_b:
            if any(_intersect(pa, pb) for pa in _expand(a) for pb in _expand(b)):
                overlaps.append((a, b))
    return overlaps


def check_write_scope(changed_files: list[str], write_scope: list[str]) -> tuple[bool, list[str]]:
    unauthorized = [f for f in changed_files if not any(path_matches_pattern(f, pat) for pat in write_scope)]
    return (len(unauthorized) == 0), unauthorized
