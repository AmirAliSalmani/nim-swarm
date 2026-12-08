"""nim_swarm.skills."""

from __future__ import annotations

import hashlib
import json
import os
import re
import yaml
from pathlib import Path
from typing import Any

from .common import SWARM_DIR_NAME, atomic_write_text, emit_event, utc_now


def skill_search_roots() -> list[Path]:
    raw_dirs: list[str] = []
    extra = os.environ.get("SWARM_EXTRA_SKILLS_DIR", "")
    if extra:
        raw_dirs.extend([d for d in extra.split(":") if d.strip()])
    env_dirs = os.environ.get("SWARM_SKILLS_DIRS", "")
    if env_dirs:
        raw_dirs.extend([d for d in env_dirs.split(":") if d.strip()])
    else:
        raw_dirs.extend([
            str(Path.home() / ".agents"),
            str(Path.home() / ".claude" / "skills"),
            str(Path.home() / ".config" / "opencode" / "skills"),
        ])
    roots: list[Path] = []
    seen: set[Path] = set()
    for d in raw_dirs:
        p = Path(d).expanduser()
        if p.is_dir():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                roots.append(rp)
    return roots


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
    if not m:
        return {}, text
    raw_fm, body = m.group(1), m.group(2)
    try:
        meta = yaml.safe_load(raw_fm)
        if isinstance(meta, dict):
            return meta, body
    except Exception:
        pass
    # Fallback line parser if frontmatter contains unquoted colons
    meta = {}
    for ln in raw_fm.splitlines():
        if ":" in ln and not ln.startswith((" ", "\t", "-")):
            k, v = ln.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, body


def scan_skills() -> dict[str, Any]:
    """Level 1 Discovery: build compact metadata catalog without loading bodies into prompts."""
    roots = skill_search_roots()
    skills: dict[str, dict[str, Any]] = {}
    duplicates: list[dict[str, str]] = []
    skip_dirs = {".git", "node_modules", ".venv", "__pycache__", ".swarm"}

    def register_skill_file(md_path: Path, root: Path) -> None:
        try:
            content = md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        meta, body = parse_frontmatter(content)
        is_skill_md = md_path.name.lower() == "skill.md"
        if not is_skill_md and not (meta.get("name") and meta.get("description")):
            return
        name = str(meta.get("name") or (md_path.parent.name if is_skill_md else md_path.stem)).strip()
        if not name:
            return
        desc = str(meta.get("description") or "").strip()
        if not desc:
            for ln in body.splitlines():
                s = ln.strip().lstrip("#").strip()
                if s:
                    desc = s[:180]
                    break
        desc = re.sub(r"\s+", " ", desc)[:220]
        # Discover sibling resource files (lazy references/scripts/templates). Symlinks are not
        # followed here, so a link back up the tree cannot loop.
        resources: list[str] = []
        if is_skill_md:
            base = md_path.parent
            found: list[str] = []
            for dpath, dnames, fnames in os.walk(base):
                dnames[:] = [d for d in dnames if d not in skip_dirs]
                for fn in fnames:
                    rel = str((Path(dpath) / fn).relative_to(base))
                    if rel != md_path.name:
                        found.append(rel)
            resources = sorted(found)[:20]

        # The hash covers the resources too: a changed reference file is a changed skill.
        h = hashlib.sha256(md_path.read_bytes() if md_path.exists() else content.encode("utf-8"))
        for rel in resources:
            h.update(rel.encode("utf-8"))
            try:
                with open(md_path.parent / rel, "rb") as rf:
                    h.update(rf.read(1 << 20))
            except OSError:
                pass
        vhash = h.hexdigest()[:12]

        entry = {
            "name": name,
            "description": desc,
            "path": str(md_path),
            "source_root": str(root),
            "version_hash": vhash,
            "dependencies": list(meta.get("dependencies") or []) if isinstance(meta.get("dependencies"), list) else [],
            "conflicts": list(meta.get("conflicts") or []) if isinstance(meta.get("conflicts"), list) else [],
            "risk": str(meta.get("risk") or "low").lower(),
            "resources": resources,
        }
        if name in skills:
            duplicates.append({"name": name, "kept": skills[name]["path"], "ignored": str(md_path)})
        else:
            skills[name] = entry

    visited: set[str] = set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
            real = os.path.realpath(dirpath)
            if real in visited:  # symlink loop or a directory reachable twice
                dirnames[:] = []
                continue
            visited.add(real)
            dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and not d.startswith("."))
            dp = Path(dirpath)
            if "SKILL.md" in filenames:
                register_skill_file(dp / "SKILL.md", root)
                continue
            for fn in sorted(filenames):
                if fn.endswith(".md") and fn.lower() not in ("readme.md", "license.md", "changelog.md"):
                    register_skill_file(dp / fn, root)

    return {
        "updated_at": utc_now(),
        "roots": [str(r) for r in roots],
        "count": len(skills),
        "skills": dict(sorted(skills.items())),
        "duplicates": duplicates,
    }


def save_skills_catalog(repo: Path | None, catalog: dict[str, Any]) -> Path:
    if repo is not None:
        out = repo / SWARM_DIR_NAME / "skills_catalog.json"
    else:
        out = Path.home() / ".config" / "nim-swarm" / "skills_catalog.json"
    atomic_write_text(out, json.dumps(catalog, indent=2) + "\n")
    return out


def load_task_skills(
    repo: Path,
    task: dict[str, Any],
    catalog: dict[str, Any],
    max_skills: int = 3,
    max_chars_per_skill: int = 10000,
) -> tuple[str, list[dict[str, str]], list[str]]:
    """Level 3 Lazy Loading: load ONLY the skills assigned to this task."""
    requested = [str(s).strip() for s in (task.get("skills") or []) if str(s).strip()]
    if not requested:
        return "", [], []

    skill_map = catalog.get("skills") or {}
    selected: list[dict[str, Any]] = []
    warnings: list[str] = []

    # Resolve requested skills + declared dependencies (bounded to max_skills)
    queue = list(requested)
    seen: set[str] = set()
    while queue and len(selected) < max_skills:
        sname = queue.pop(0)
        if sname in seen:
            continue
        seen.add(sname)
        entry = skill_map.get(sname)
        if not entry:
            warnings.append(f"Requested skill '{sname}' not found in registry.")
            continue
        selected.append(entry)
        for dep in entry.get("dependencies") or []:
            if dep not in seen and dep in skill_map:
                queue.append(dep)

    picked = {s["name"] for s in selected}
    dropped = list(dict.fromkeys(q for q in queue if q not in picked and q in skill_map))
    if dropped:
        warnings.append(f"Capped skills at {max_skills}; dropped (requested or dependency): {dropped}")

    # Check declared conflicts
    sel_names = {s["name"] for s in selected}
    for s in selected:
        for c in s.get("conflicts") or []:
            if c in sel_names:
                warnings.append(f"Conflict declared between skills '{s['name']}' and '{c}'.")

    sections: list[str] = []
    loaded_meta: list[dict[str, str]] = []
    for s in selected:
        p = Path(s["path"])
        try:
            _, body = parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        except OSError as e:
            warnings.append(f"Failed reading skill '{s['name']}': {e}")
            continue
        body = body.strip()
        if len(body) > max_chars_per_skill:
            body = body[:max_chars_per_skill] + f"\n\n[Truncated at {max_chars_per_skill} chars; read full file at {p} if needed]"
        res_note = ""
        if s.get("resources"):
            res_note = f"\nAvailable lazy resource files in {p.parent}: {', '.join(s['resources'][:10])}"
        sections.append(f"### SKILL: {s['name']} (hash={s['version_hash']})\n{body}{res_note}")
        loaded_meta.append({"name": s["name"], "version_hash": s["version_hash"], "path": s["path"]})
        emit_event(repo, "SKILL_LOADED", task_id=task["id"], skill=s["name"], version_hash=s["version_hash"])

    block = ""
    if sections:
        block = "\n\n## ASSIGNED SKILLS (Follow these guidelines for this task)\n" + "\n\n".join(sections)
    return block, loaded_meta, warnings
