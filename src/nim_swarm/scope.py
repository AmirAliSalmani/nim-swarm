"""nim_swarm.scope."""

from __future__ import annotations

import fnmatch


def normalize_rel(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def path_matches_pattern(rel_path: str, pattern: str) -> bool:
    rel_path = normalize_rel(rel_path)
    pat = normalize_rel(pattern)
    if not pat:
        return False
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        return rel_path == prefix or rel_path.startswith(prefix + "/")
    if "*" in pat or "?" in pat or "[" in pat:
        return fnmatch.fnmatch(rel_path, pat)
    return rel_path == pat or rel_path.startswith(pat + "/")


def scopes_overlap(scope_a: list[str], scope_b: list[str]) -> list[tuple[str, str]]:
    overlaps: list[tuple[str, str]] = []
    for a in scope_a:
        na = normalize_rel(a)
        pa = na[:-3].rstrip("/") if na.endswith("/**") else na
        for b in scope_b:
            nb = normalize_rel(b)
            pb = nb[:-3].rstrip("/") if nb.endswith("/**") else nb
            if (
                na == nb
                or path_matches_pattern(pa, nb)
                or path_matches_pattern(pb, na)
                or (pa and pb and (pa.startswith(pb + "/") or pb.startswith(pa + "/")))
            ):
                overlaps.append((a, b))
    return overlaps


def check_write_scope(changed_files: list[str], write_scope: list[str]) -> tuple[bool, list[str]]:
    unauthorized = [f for f in changed_files if not any(path_matches_pattern(f, pat) for pat in write_scope)]
    return (len(unauthorized) == 0), unauthorized
