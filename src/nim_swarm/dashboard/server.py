"""nim_swarm.dashboard.server."""

from __future__ import annotations

import http.server
import urllib.parse
import argparse
import hmac
import json
import secrets
import signal
import traceback
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from .. import __version__
from ..agents import parse_opencode_jsonl
from ..common import H_PROTO, SWARM_DIR_NAME, TASKS_FILE_NAME, check_proxy_health, clean_env, emit_event, read_control, run_cmd, tail_lines
from ..gitops import git_current_branch, git_head, git_root
from ..tasks import load_tasks_doc

DASHBOARD_HTML_PATH = Path(__file__).with_name("index.html")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")


def check_request(headers: Any, method: str, path: str, token: str, allowed_hosts: set[str]) -> int | None:
    """Return an HTTP error status for a request the dashboard must refuse, else None."""
    if (headers.get("Host") or "") not in allowed_hosts:
        return 403
    if path.startswith("/api/"):
        if not hmac.compare_digest((headers.get("X-Swarm-Token") or "").encode(), token.encode()):
            return 403
        if method == "POST":
            ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return 415
    return None


def compute_effectiveness(metrics: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sk: dict[str, dict[str, int]] = {}
    md: dict[str, dict[str, float]] = {}
    for m in metrics:
        ok_test = 1 if m.get("tests_passed") else 0
        ok_app = 1 if m.get("final_status") in ("APPROVED", "INTEGRATED", "AWAITING_APPROVAL") else 0
        for s in m.get("skills_used") or []:
            row = sk.setdefault(s, {"uses": 0, "tests": 0, "app": 0})
            row["uses"] += 1
            row["tests"] += ok_test
            row["app"] += ok_app
        mname = str(m.get("logical_model") or "unknown")
        mrow = md.setdefault(mname, {"runs": 0.0, "pass": 0.0, "sec": 0.0})
        mrow["runs"] += 1.0
        mrow["pass"] += float(ok_test)
        mrow["sec"] += float(m.get("total_seconds") or 0.0)

    sk_list = [
        {
            "skill": k,
            "uses": v["uses"],
            "test_pass_rate": round(100 * v["tests"] / v["uses"]),
            "approve_rate": round(100 * v["app"] / v["uses"]),
        }
        for k, v in sorted(sk.items(), key=lambda x: -x[1]["uses"])
    ]
    md_list = [
        {
            "model": k,
            "runs": int(v["runs"]),
            "pass_rate": round(100 * v["pass"] / v["runs"]),
            "avg_sec": round(v["sec"] / v["runs"], 1),
        }
        for k, v in sorted(md.items(), key=lambda x: -x[1]["runs"])
    ]
    return sk_list, md_list


def cmd_ui(args: argparse.Namespace) -> int:
    repo = git_root()
    proxy_port = int(os.environ.get("SWARM_PROXY_PORT", "4000"))
    host = args.host
    ui_port = int(args.port)
    if host not in LOOPBACK_HOSTS and not getattr(args, "allow_remote", False):
        print(f"Refusing to bind the Control Center to {host}: it can start agents and approve work. "
              "Pass --allow-remote if you really want that.", file=sys.stderr)
        return 2
    token = secrets.token_urlsafe(32)
    allowed_hosts = {f"127.0.0.1:{ui_port}", f"localhost:{ui_port}"}
    if host not in LOOPBACK_HOSTS:
        allowed_hosts.add(f"{host}:{ui_port}")
    ui_log = repo / SWARM_DIR_NAME / "ui.log"
    swarm_cmd = [sys.executable, "-m", "nim_swarm"]

    health_cache = {"at": -1e9, "ok": False}

    def cached_proxy_health() -> bool:
        # The dashboard polls every few seconds; probing the proxy each time is wasted work.
        now = time.monotonic()
        if now - health_cache["at"] > 10:
            health_cache.update(at=now, ok=check_proxy_health(proxy_port))
        return health_cache["ok"]

    job_lock = threading.Lock()
    job_state: dict[str, Any] = {"proc": None, "name": None, "lines": []}

    def start_bg_job(name: str, cmd_list: list[str]) -> str:
        with job_lock:
            cur = job_state["proc"]
            if cur is not None and cur.poll() is None:
                return f"Busy: '{job_state['name']}' is already running."
            job_state["name"] = name
            job_state["lines"] = [f"$ {' '.join(cmd_list)}\n"]
            proc = subprocess.Popen(
                cmd_list, cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, env=clean_env({"SWARM_PROXY_PORT": str(proxy_port)}),
                start_new_session=True,
            )
            job_state["proc"] = proc

        def reader():
            assert proc.stdout is not None
            for line in proc.stdout:
                with job_lock:
                    job_state["lines"].append(line)
                    if len(job_state["lines"]) > 120:
                        job_state["lines"] = job_state["lines"][-120:]
            rc = proc.wait()
            with job_lock:
                job_state["lines"].append(f"\n[Finished rc={rc}]\n")

        threading.Thread(target=reader, daemon=True).start()
        return f"Started '{name}' in background..."

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def send_json(self, code: int, obj: Any) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _guarded(self, method: str, fn) -> None:
            path = urllib.parse.urlparse(self.path).path
            err = check_request(self.headers, method, path, token, allowed_hosts)
            if err is not None:
                self.send_json(err, {"error": {403: "forbidden", 415: "Content-Type must be application/json"}[err]})
                return
            try:
                fn()
            except Exception as e:  # never drop the connection silently
                ui_log.parent.mkdir(parents=True, exist_ok=True)
                with open(ui_log, "a", encoding="utf-8") as f:
                    f.write(f"--- {method} {self.path}\n{traceback.format_exc()}\n")
                try:
                    self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
                except Exception:
                    pass

        def do_GET(self):
            self._guarded("GET", self._get)

        def do_POST(self):
            self._guarded("POST", self._post)

        def _get(self):
            parsed_url = urllib.parse.urlparse(self.path)
            if parsed_url.path == "/":
                raw = DASHBOARD_HTML_PATH.read_text(encoding="utf-8").replace("{{SWARM_TOKEN}}", token).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed_url.path == "/api/diff":
                qs = urllib.parse.parse_qs(parsed_url.query)
                tid = (qs.get("task_id") or [""])[0]
                if not (repo / TASKS_FILE_NAME).exists():
                    self.send_json(404, {"error": "No tasks.yaml"})
                    return
                doc = load_tasks_doc(repo)
                matches = [t for t in doc["tasks"] if t["id"] == tid]
                if not matches:
                    self.send_json(404, {"error": f"Unknown task {tid}"})
                    return
                t = matches[0]
                br = t.get("branch")
                base = t.get("base_commit") or git_head(repo)
                commit = t.get("commit_hash") or br
                if not commit:
                    self.send_json(200, {"diff": f"No branch or commit recorded for {tid} yet."})
                    return
                log_res = run_cmd(["git", "log", "--oneline", f"{base}..{commit}"], cwd=repo, timeout=15)
                diff_res = run_cmd(["git", "diff", f"{base}..{commit}"], cwd=repo, timeout=20)
                out = f"=== Commits ({base[:8]}..{commit[:12]}) ===\n{log_res.stdout}\n=== Diff ===\n{diff_res.stdout[:40000]}"
                self.send_json(200, {"diff": out})
                return

            if parsed_url.path == "/api/state":
                tasks, workers = [], []
                state_error = None
                if (repo / TASKS_FILE_NAME).exists():
                    try:
                        doc = load_tasks_doc(repo)
                        tasks = doc.get("tasks") or []
                        for t in tasks:
                            att = int(t.get("attempts") or 0)
                            if att > 0:
                                lp = repo / SWARM_DIR_NAME / f"{t['id']}_attempt{att}.jsonl"
                                parsed = parse_opencode_jsonl(lp)
                                workers.append({
                                    "task_id": t["id"], "status": t.get("status", "READY"),
                                    "model": t.get("assigned_model", "-"), "attempt": att,
                                    "tool_calls": parsed["tool_calls"], "tool_errors": parsed["tool_errors"],
                                    "input_tokens": parsed["input_tokens"], "output_tokens": parsed["output_tokens"],
                                    "events": parsed["events"],
                                })
                    except Exception as e:
                        tasks, workers = [], []
                        state_error = f"tasks.yaml: {type(e).__name__}: {e}"

                metrics = []
                mp = repo / SWARM_DIR_NAME / "metrics.jsonl"
                if mp.exists():
                    for ln in tail_lines(mp, 80):
                        if ln.strip():
                            try:
                                metrics.append(json.loads(ln))
                            except Exception:
                                pass

                events = []
                ep = repo / SWARM_DIR_NAME / "events.jsonl"
                if ep.exists():
                    for ln in tail_lines(ep, 80):
                        if ln.strip():
                            try:
                                events.append(json.loads(ln))
                            except Exception:
                                pass

                cat_path = repo / SWARM_DIR_NAME / "skills_catalog.json"
                skills_list = []
                skills_count = 0
                if cat_path.exists():
                    try:
                        cat = json.loads(cat_path.read_text(encoding="utf-8"))
                        skills_count = cat.get("count", 0)
                        skills_list = list((cat.get("skills") or {}).values())
                    except Exception:
                        pass

                skill_stats, model_stats = compute_effectiveness(metrics)

                with job_lock:
                    p = job_state["proc"]
                    active_name = job_state["name"] if (p is not None and p.poll() is None) else None
                    out_txt = "".join(job_state["lines"][-60:])

                self.send_json(200, {
                    "repo": repo.name,
                    "branch": git_current_branch(repo),
                    "proxy_port": proxy_port,
                    "proxy_healthy": cached_proxy_health(),
                    "paused": read_control(repo).get("paused", False),
                    "running_job": active_name,
                    "job_output": out_txt,
                    "tasks": tasks,
                    "workers": workers,
                    "events": events,
                    "metrics": metrics,
                    "skills_count": skills_count,
                    "skills_list": skills_list,
                    "skill_stats": skill_stats,
                    "model_stats": model_stats,
                    "error": state_error,
                })
                return

            self.send_response(404)
            self.end_headers()

        def _post(self):
            if urllib.parse.urlparse(self.path).path != "/api/action":
                self.send_json(404, {"error": "not found"})
                return
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                if ln < 0 or ln > 65536:
                    raise ValueError("bad Content-Length")
                body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
            except (ValueError, UnicodeDecodeError) as e:
                self.send_json(400, {"error": f"invalid request body: {e}"})
                return
            action = str(body.get("action", ""))
            tid = str(body.get("task_id", ""))

            if action == "run":
                self.send_json(200, {"output": start_bg_job("sw run --max-workers 2", [*swarm_cmd, "run", "--max-workers", "2"])})
            elif action == "race" and tid:
                self.send_json(200, {"output": start_bg_job(f"sw race {tid}", [*swarm_cmd, "race", tid])})
            elif action == "merge":
                self.send_json(200, {"output": start_bg_job("sw merge", [*swarm_cmd, "merge"])})
            elif action == "pair":
                self.send_json(200, {"output": start_bg_job("opencode pair", ["opencode", "pair"])})
            elif action in ("validate", "skills", "pause", "resume"):
                res = run_cmd([*swarm_cmd, action], cwd=repo, timeout=30)
                self.send_json(200, {"output": (res.stdout + res.stderr).strip()})
            elif action in ("approve", "retry") and tid:
                res = run_cmd([*swarm_cmd, action, tid], cwd=repo, timeout=30)
                self.send_json(200, {"output": (res.stdout + res.stderr).strip()})
            elif action == "stop_job":
                with job_lock:
                    p = job_state["proc"]
                    if p is not None and p.poll() is None:
                        try:
                            os.killpg(p.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        job_state["lines"].append("\n[Terminated by user]\n")
                        emit_event(repo, "RUN_STOPPED", job=job_state["name"])
                        msg = f"Stopped: {job_state['name']}"
                    else:
                        msg = "No active job running."
                self.send_json(200, {"output": msg})
            else:
                self.send_json(400, {"output": f"Unknown action: {action}"})

    url = f"{H_PROTO}{host}:{ui_port}"
    print(f"Swarm Project Control Center v{__version__} running at: {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_open and host in ("127.0.0.1", "localhost"):
        webbrowser.open(url)

    srv = http.server.ThreadingHTTPServer((host, ui_port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nControl Center closed.")
        srv.server_close()
    return 0
