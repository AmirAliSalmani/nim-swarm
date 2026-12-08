# nim-swarm 1.6

## What it is

nim-swarm is a local multi-agent coding dispatcher. You describe work as tasks in `tasks.yaml`. Each task runs as an OpenCode agent in its own git worktree. A task passes only after these gates:

1. Its writes stay inside the task's `write_scope`.
2. Its `verify_cmds` pass.
3. An independent LLM reviewer approves it.
4. A human approves it, if the task is high-risk.

Approved work is merged onto a separate `swarm/integration` branch, never onto `main`.

All model traffic goes through a local LiteLLM proxy that routes to NVIDIA NIM across two accounts. There are two front ends:

- `sw`: the OpenCode dispatcher, CLI, and dashboard.
- `cs`: Claude Code pointed at the same proxy, with NIM-backed subagents.

## Requirements

| Tool | Tested version | Notes |
|---|---|---|
| Python | 3.10 – 3.14 (CI: 3.10 and 3.14) | needs PyYAML (`pip install pyyaml`) |
| git | 2.30+ | worktrees |
| OpenCode | v2.4.5 | `opencode run --auto` |
| LiteLLM proxy | 1.104.0 | `pip install 'litellm[proxy]'` |
| Claude Code | optional | only for `cs` |

You also need two NVIDIA API keys (build.nvidia.com) and a LiteLLM master key of your choosing.

## Install

```bash
./install.sh                  # copies the package into ~/.local/share/nim-swarm, launchers into ~/.local/bin
./install.sh --dev            # symlinks the package to this checkout instead (edits take effect immediately)
./install.sh --with-systemd   # also renders ~/.config/systemd/user/nim-swarm-proxy.service (does not enable it)
./uninstall.sh                # removes everything install.sh created except keys.env and config.yaml
```

`install.sh` checks for `git`, `python3`+PyYAML, `litellm` and `opencode` first, and writes nothing if any of them is missing.

- **Your proxy config:** an existing `~/.config/nim-swarm/config.yaml` is never overwritten. If the shipped config differs, the new one is written next to it as `config.yaml.new` for you to merge.
- **Your keys:** `keys.env` is created once, mode 600. Fill in `NVIDIA_PRIMARY_KEY`, `NVIDIA_SECONDARY_KEY` and `LITELLM_MASTER_KEY`.

## Quickstart

```bash
cd my-project && sw init      # opencode.json, tasks.yaml, SPEC.md, DECISIONS.md, .swarm/ in .gitignore
$EDITOR SPEC.md tasks.yaml
sw validate                   # schema, DAG, scope overlap, skills
sw run                        # dispatch on two lanes until nothing is runnable
sw status                     # or: sw ui  (dashboard on 127.0.0.1:4099)
sw approve T3                 # high-risk tasks wait for you
sw merge                      # merge approved tasks into swarm/integration and run final_verify_cmds
git merge swarm/integration   # main is yours: nim-swarm never updates it
```

Other commands:

| Command | What it does |
|---|---|
| `sw race <ID>` | Best-of-2: two models attempt the task, a judge picks one, and the normal review applies. |
| `sw retry <ID>` | Re-queue a task. |
| `sw pause` / `sw resume` | Pause and resume dispatching. |
| `sw skills` | Show the skill index. |
| `cs --smoke` | Proxy check for Claude Code. |

## Architecture

```
tasks.yaml ──► dispatcher (sw run) ── two lanes: worker-A=coder (acct A), worker-B=coder-b (acct B)
                   │
                   ├─► git worktree per task  (~/.cache/nim-swarm/wt/<repo>-<hash>/<id>, branch agent/<id>)
                   │      └─ opencode run --auto  (own process group; killed on stop/timeout)
                   ├─► write-scope check ─► verify_cmds ─► commit in-scope files only
                   ├─► main-repo fingerprint check (flags writes outside the worktree)
                   ├─► independent review (reviewer model, fail-closed) ─► risk gate
                   ▼
              APPROVED ──► sw merge ──► swarm/integration (persistent; final_verify_cmds; rollback on failure)
```

All writes to `tasks.yaml` go through one locked read-modify-write path. That path uses a thread lock plus `flock` on `.swarm/state.lock`, so `sw approve` during a run is never lost.

A crashed or stopped run gives each `RUNNING` task its attempt back.

The append-only logs are `.swarm/events.jsonl` and `.swarm/metrics.jsonl`.

## tasks.yaml schema

Document-level fields:

| Field | Default | Meaning |
|---|---|---|
| `contract_version` | `1` | Shown in prompts and status. |
| `spec_status` | `NORMAL` | `DEGRADED` blocks `sw merge` unless you pass `--allow-degraded`. |
| `baseline_cmds` | `[]` | Run on a clean checkout of the run base before dispatch. If they fail, the run exits with code 3 (`BASELINE FAILED`) unless you pass `--allow-failing-baseline`. |
| `final_verify_cmds` | `[]` | Run on the integration branch by `sw merge`, together with every merged task's `verify_cmds`. |
| `final_verify_timeout_seconds` | `600` | Per-command timeout for `final_verify_cmds`. |
| `review_max_diff_chars` | `60000` | Larger diffs go to `NEEDS_REVIEW` without calling the reviewer. A partial review never approves. |
| `tasks` | — | List of tasks, described below. |

Task fields:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | 1–64 chars of `A-Z a-z 0-9 . _ -`, starting with a letter or digit. Must be unique, ignoring case. |
| `title` | yes | Short description. |
| `write_scope` | yes | Glob patterns the agent may write (see "Write-scope globs"). |
| `verify_cmds` | yes | Shell commands that must pass in the worktree. |
| `acceptance_criteria` | yes | List of strings given to the worker and the reviewer. |
| `depends_on` | no | Task ids that must be `APPROVED`/`INTEGRATED` first. Their commits are merged into this task's base. |
| `risk` | no | `low` / `medium` (default) / `high`. High risk always waits for `sw approve`. With `--skip-review`, only low risk auto-approves. |
| `skills` | no | Skill names from `sw skills`. At most 3 are loaded, dependencies included. |
| `max_attempts` | no | Default 3. |
| `max_runtime_seconds` | no | Agent timeout, default 600. |
| `verify_timeout_seconds` | no | Per-command timeout for `verify_cmds`, default 180. |
| `preferred_model` | no | Model alias for attempt 1. |
| `status` | no | Managed by the dispatcher. Default `READY`. |

## Status lifecycle

| Status | Meaning | Leaves by |
|---|---|---|
| `READY` | Never attempted, or handed back with no attempts. | Dispatch → `RUNNING`. |
| `RUNNING` | An agent is working on it. | Any outcome below. A crash or stop hands it back with the attempt refunded. |
| `CHANGES_REQUIRED` | Tests, scope or review failed. Attempts remain. | Re-dispatched automatically with feedback. |
| `NEEDS_REVIEW` | The reviewer was unavailable, the diff was too large, or the reply was invalid JSON. | `sw approve` or `sw retry`. |
| `NEEDS_HUMAN` | Out of attempts, repeated identical failure, dependency/merge conflict, two internal errors, or the main repo was modified during the attempt. | `sw retry` or `sw approve`. |
| `AWAITING_APPROVAL` | Passed everything, but the task is high-risk, or the review was skipped on a non-low-risk task. | `sw approve` → `APPROVED`. |
| `APPROVED` | Ready to merge. | `sw merge` → `INTEGRATED`. |
| `INTEGRATED` | On `swarm/integration`. | `sw merge --rebuild` re-merges it. |
| `FAILED` | Reserved for manual use. | `sw retry`. |

`sw retry` is accepted only from `CHANGES_REQUIRED`, `NEEDS_HUMAN`, `NEEDS_REVIEW` and `FAILED`.

`sw approve` requires a commit that is still on the task's branch.

## Write-scope globs

Patterns are matched one path segment at a time against repo-relative paths:

- `*` matches within one segment.
- `**` matches zero or more whole segments.

So `src/*.py` matches `src/a.py` but not `src/x/a.py`; `src/**/*.py` matches both.

A pattern without wildcards matches that file exactly, or everything under it if it names a directory.

Two tasks whose scopes could match the same path are rejected by `sw validate`, unless one depends on the other.

## What is and isn't enforced

Enforced by the dispatcher:

- **Scope:** files changed outside `write_scope` reject the attempt. Files that the verify commands touch outside the scope are discarded, not committed.
- **Verification:** an attempt only passes if `verify_cmds` pass, and only after the baseline passed.
- **Review:** the independent review is fail-closed. Truncated input is always labeled.
- **Main repo:** any change to the main checkout (HEAD or working tree, ignoring `.swarm/` and `tasks.yaml`) while an agent runs marks the attempt `NEEDS_HUMAN`.

Not enforced:

- **No sandbox:** agents run as you, with full shell and network access. There is no OS sandbox. A malicious or confused agent can read your files and keys, or write outside its worktree. The main-repo check detects the most common case after the fact; it does not prevent it.
- **Your own commands:** `verify_cmds` and `baseline_cmds` are run by your shell as written.

## Accounts and fallbacks

There are two NVIDIA accounts. Each alias prefers one account (`order: 1`) and spills over to the other (`order: 2`). Every deployment is capped at `rpm: 35`, under the 40 RPM per-account limit. Rate-limit errors are not retried.

| Alias | Model | Preferred account | Fallback alias |
|---|---|---|---|
| `architect` | Kimi K3.1 Pro | A | none (never downgrades silently) |
| `architect-b` | Kimi K3.1 Pro | B | none |
| `coder` | Inkling 2 Small | A | `coder-alt` |
| `coder-b` | Inkling 2 Small | B | `coder-alt` |
| `coder-alt` | MiniMax M3.1 Flash | B | `coder-b` |
| `reviewer` | Step 5 Preview | B | `reviewer-backup` (Mistral Large 4) |
| `fast` | Nemotron 3.5 Super VL | A | `fast-backup` (Nemotron 3.5 Lightning) |

Escalation stays on the lane's account:

1. Attempt 1 uses the lane model.
2. Attempt 2 uses that lane's architect (`architect` on lane A, `architect-b` on lane B).
3. Attempts 3 and later use `coder-alt`.

`rpm` is enforced per deployment, not per account. With every alias busy at once, one account can briefly exceed 40 RPM; the proxy's `global_max_parallel_requests: 3` keeps this rare.

**Unverified context limits:** the `limit.context` values in `src/nim_swarm/templates/opencode.json` (1,000,000 for every alias except `fast`, which is 262,144) could not be checked against NVIDIA model cards, which were not reachable when 1.6 was prepared. Check them before relying on very long contexts.

**NVIDIA terms:** using two accounts to raise throughput may be restricted by NVIDIA's API terms of service. Read them for your own use; nim-swarm makes no claim either way.

## main is never updated

`sw merge` only moves `swarm/integration`:

- It syncs `swarm/integration` with your current HEAD first.
- If a merge conflicts or a final verify fails, it rolls `swarm/integration` back.
- `sw merge --rebuild` recreates `swarm/integration` from HEAD and re-merges every approved and integrated task.

Bringing the result into `main` is your decision: `git merge swarm/integration`.

## Dashboard security

`sw ui` binds to `127.0.0.1:4099`.

Every API call needs:

- a per-session token, served only in the page itself;
- a loopback `Host` header;
- a JSON body for POSTs.

These rules block cross-site requests and DNS rebinding. Binding to another interface requires `--allow-remote`. Anyone who can reach that interface and load the page can then control the swarm, so only do this on a trusted network.

## Troubleshooting

| Problem | What to do |
|---|---|
| An error message isn't enough | Rerun with `SWARM_DEBUG=1 sw <cmd>` to print the full traceback. |
| A dashboard request fails | The server's traceback is in `.swarm/ui.log`. |
| You need to know what an agent did | Read `.swarm/<ID>_attempt<N>.jsonl` and `.stderr`, plus `.swarm/events.jsonl`. |
| `swarm/integration` looks wrong, or `main` moved underneath it | `sw merge --rebuild`. |
| Stale worktrees | They live under `~/.cache/nim-swarm/wt/` (or `$SWARM_WORKTREE_ROOT`). The dispatcher prunes stale ones itself; `git worktree prune` cleans up by hand. |
| A run was killed | The next `sw run` hands `RUNNING` tasks back with their attempt refunded. |
| Proxy problems | Run `sw proxy-stop; sw proxy-start` and read `~/.config/nim-swarm/proxy_4000.log`. The log rotates at 5 MB. |
| `BASELINE FAILED` | Your base already fails `baseline_cmds`. Fix it, or pass `--allow-failing-baseline` knowingly. |

## License

MIT — see [LICENSE](LICENSE).
