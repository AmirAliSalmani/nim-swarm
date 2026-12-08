"""nim_swarm.gitops."""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from .common import run_cmd, worktree_root
from .scope import normalize_rel


def git_root(start: Path | None = None) -> Path:
    res = run_cmd(["git", "rev-parse", "--show-toplevel"], cwd=start or Path.cwd(), timeout=15)
    if res.returncode != 0:
        raise RuntimeError("Current directory is not inside a Git repository.")
    return Path(res.stdout.strip()).resolve()


def git_head(repo: Path) -> str:
    res = run_cmd(["git", "rev-parse", "HEAD"], cwd=repo, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Repository has no commits yet: {res.stderr.strip()}")
    return res.stdout.strip()


def git_current_branch(repo: Path) -> str:
    res = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, timeout=15)
    return res.stdout.strip() if res.returncode == 0 else "main"


def collect_modified_files(wt: Path, base_commit: str) -> list[str]:
    files: set[str] = set()
    diff_res = run_cmd(["git", "diff", "--name-only", "-z", f"{base_commit}..HEAD"], cwd=wt, timeout=30)
    if diff_res.returncode == 0 and diff_res.stdout:
        for entry in diff_res.stdout.split("\x00"):
            if entry:
                files.add(normalize_rel(entry))

    st_res = run_cmd(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=wt, timeout=30)
    if st_res.returncode != 0:
        raise RuntimeError(f"git status failed: {st_res.stderr}")

    tokens = st_res.stdout.split("\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok:
            i += 1
            continue
        code = tok[:2]
        path_part = tok[3:]
        if path_part:
            files.add(normalize_rel(path_part))
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            if i + 1 < len(tokens) and tokens[i + 1]:
                files.add(normalize_rel(tokens[i + 1]))
            i += 2
        else:
            i += 1

    return [f for f in sorted(files) if not ("__pycache__" in f.split("/") or f.endswith(".pyc"))]


def worktree_path_for(repo: Path, suffix: str) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", repo.name)[:24]
    h = hashlib.sha1(str(repo).encode("utf-8")).hexdigest()[:8]
    return worktree_root() / f"{slug}-{h}" / suffix


def prepare_worktree(repo: Path, wt: Path, branch: str, base_commit: str, reset: bool = False) -> None:
    wt.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(["git", "worktree", "prune"], cwd=repo, timeout=15)
    if wt.exists():
        if reset:
            run_cmd(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, timeout=30)
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
        else:
            return
    if reset:
        run_cmd(["git", "branch", "-D", branch], cwd=repo, timeout=15)

    br_check = run_cmd(["git", "rev-parse", "--verify", branch], cwd=repo, timeout=15)
    if br_check.returncode == 0:
        res = run_cmd(["git", "worktree", "add", str(wt), branch], cwd=repo, timeout=30)
    else:
        res = run_cmd(["git", "worktree", "add", "-b", branch, str(wt), base_commit], cwd=repo, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {res.stderr.strip()}")


# Files the dispatcher itself writes in the main checkout while agents run.
FINGERPRINT_IGNORE = (".swarm/", "tasks.yaml")


def main_repo_fingerprint(repo: Path) -> tuple[str, list[str]]:
    """(HEAD sha, sorted porcelain entries) of the main checkout, minus the dispatcher's own state files."""
    head = run_cmd(["git", "rev-parse", "HEAD"], cwd=repo, timeout=15).stdout.strip()
    out = run_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain=v1", "--untracked-files=all"],
                  cwd=repo, timeout=30).stdout
    entries = []
    for line in out.splitlines():
        path = line[3:]
        if path.startswith(FINGERPRINT_IGNORE[0]) or path == FINGERPRINT_IGNORE[1]:
            continue
        if path.startswith(".tasks.yaml.") and path.endswith(".tmp"):
            continue  # atomic_write_text's temp file for a concurrent state save
        # A file that was already dirty keeps the same status line when edited again, so the
        # entry carries its size and mtime too.
        target = path.split(" -> ")[-1].strip('"')
        try:
            st = (repo / target).stat()
            ident = f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            ident = "-"
        entries.append(f"{line}\t{ident}")
    return head, sorted(entries)


def fingerprint_changes(before: tuple[str, list[str]], after: tuple[str, list[str]]) -> list[str]:
    """Human-readable list of what differs between two fingerprints (empty when identical)."""
    changed = sorted({e[3:].split("\t")[0] for e in set(before[1]) ^ set(after[1])})
    if before[0] != after[0]:
        changed.insert(0, f"HEAD {before[0][:8]} -> {after[0][:8]}")
    return changed


def remove_worktree(repo: Path, wt: Path) -> None:
    if wt.exists():
        run_cmd(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, timeout=30)
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    run_cmd(["git", "worktree", "prune"], cwd=repo, timeout=15)


def commit_worktree_changes(wt: Path, message: str, paths: list[str]) -> str:
    """Stage exactly `paths` (literal pathspecs, deletions included) and commit them; return HEAD."""
    for rel in paths:
        run_cmd(["git", "add", "-A", "--", f":(literal){rel}"], cwd=wt, timeout=20)
    diff_cached = run_cmd(["git", "diff", "--cached", "--quiet"], cwd=wt, timeout=20)
    if paths and diff_cached.returncode != 0:
        res = run_cmd(
            ["git", "-c", "user.name=Swarm Worker", "-c", "user.email=swarm@local", "commit", "-m", message],
            cwd=wt,
            timeout=30,
        )
        if res.returncode != 0:
            raise RuntimeError(f"git commit failed: {res.stderr.strip()}")
    return git_head(wt)


def branch_exists(repo: Path, branch: str) -> bool:
    return run_cmd(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=repo, timeout=15).returncode == 0


def rev_parse(repo: Path, rev: str) -> str:
    res = run_cmd(["git", "rev-parse", "--verify", f"{rev}^{{commit}}"], cwd=repo, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Unknown revision {rev}: {res.stderr.strip()}")
    return res.stdout.strip()


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return run_cmd(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=repo, timeout=15).returncode == 0


def branch_contains(repo: Path, branch: str, commit: str) -> bool:
    return is_ancestor(repo, commit, f"refs/heads/{branch}")


def resolve_run_base(repo: Path, integ_branch: str = "swarm/integration") -> str:
    """Commit new task worktrees start from: HEAD or the integration tip, whichever contains the other."""
    head = git_head(repo)
    if not branch_exists(repo, integ_branch):
        return head
    integ = rev_parse(repo, f"refs/heads/{integ_branch}")
    if is_ancestor(repo, integ, head):
        return head
    if is_ancestor(repo, head, integ):
        return integ
    raise RuntimeError(f"HEAD and {integ_branch} have diverged; run 'sw merge' to sync them")


INTEGRATION_IDENTITY = ["-c", "user.name=Swarm Integrator", "-c", "user.email=swarm@local"]


def open_integration_worktree(repo: Path, integ_branch: str = "swarm/integration") -> Path:
    """Check out the (persistent) integration branch in its worktree, creating it at HEAD if missing."""
    wt = worktree_path_for(repo, "integration")
    if wt.exists():
        remove_worktree(repo, wt)
    if branch_exists(repo, integ_branch):
        prepare_worktree(repo, wt, integ_branch, git_head(repo), reset=False)
    else:
        prepare_worktree(repo, wt, integ_branch, git_head(repo), reset=True)
    return wt


def sync_integration_into(repo: Path, wt: Path) -> None:
    """Merge the user's HEAD into the integration worktree unless it is already contained."""
    head = git_head(repo)
    if is_ancestor(wt, head, "HEAD"):
        return
    res = run_cmd(["git", *INTEGRATION_IDENTITY, "merge", "--no-edit", head], cwd=wt, timeout=60)
    if res.returncode != 0:
        run_cmd(["git", "merge", "--abort"], cwd=wt, timeout=15)
        raise RuntimeError(
            f"Syncing swarm/integration with HEAD ({head[:8]}) conflicts; resolve manually with "
            f"'git checkout swarm/integration && git merge {head[:8]}'"
        )


def sync_integration(repo: Path, integ_branch: str = "swarm/integration") -> None:
    """Make the integration branch (if any) contain HEAD, so new runs see both."""
    if not branch_exists(repo, integ_branch):
        return
    integ = rev_parse(repo, f"refs/heads/{integ_branch}")
    if is_ancestor(repo, git_head(repo), integ):
        return
    wt = open_integration_worktree(repo, integ_branch)
    try:
        sync_integration_into(repo, wt)
    finally:
        remove_worktree(repo, wt)


def discard_worktree_changes(wt: Path) -> list[str]:
    """Drop every uncommitted change (tracked edits and untracked files, ignored files kept); return the paths."""
    st = run_cmd(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=wt, timeout=30)
    paths: list[str] = []
    tokens = st.stdout.split("\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok:
            paths.append(normalize_rel(tok[3:]))
            if tok[0] in ("R", "C"):
                i += 1
        i += 1
    if paths:
        run_cmd(["git", "reset", "-q"], cwd=wt, timeout=30)
        run_cmd(["git", "checkout", "--", "."], cwd=wt, timeout=30)
        run_cmd(["git", "clean", "-fdq"], cwd=wt, timeout=30)
    return sorted(set(paths))


def task_has_live_commit(repo: Path, task: dict) -> bool:
    """True when the task's verified commit is on its branch and the branch has work beyond its base."""
    branch, commit, base = task.get("branch"), task.get("commit_hash"), task.get("base_commit")
    if not branch or not commit or not branch_exists(repo, branch):
        return False
    if not branch_contains(repo, branch, commit):
        return False
    tip = rev_parse(repo, f"refs/heads/{branch}")
    return not (base and tip == rev_parse(repo, base))
