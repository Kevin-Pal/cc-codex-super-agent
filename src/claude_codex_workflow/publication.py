"""Offline publication parity checks. Never run registered shell hooks or auth tools."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

SCHEMA = 1
SCANNERS = ("gitleaks", "trufflehog", "detect-secrets", "git-secrets", "trivy")
ROLES = ("claude-codex-router", "claude-codex-worker", "consult-gpt-pro")
SECRET = re.compile(r"-----BEGIN [^\n]*PRIVATE KEY-----[\s\S]*?-----END [^\n]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-(?:ant-|proj-)?)[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def normalize(text, home, state=None, source=None, project=None, redact=True):
    text = str(text)
    for path, label in ((source, "<RELEASE>"), (project, "<PROJECT>"), (state, "<CCW_HOME>"), (home, "<HOME>")):
        if path:
            text = text.replace(str(path), label)
    if not redact:
        return text  # Only used as hash input, never emitted as text.
    text = SECRET.sub("<SECRET>", text)
    text = re.sub(r"(?im)^.*(?:api[_-]?key|password|access[_-]?token|authorization\s*[:=]|secret\s*[:=]).*$", "<REDACTED-LINE>", text)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "<EMAIL>", text)
    text = re.sub(r"/(?:home|Users)/[^/\s]+", "<OTHER_HOME>", text)
    return text


def read_text(path):
    path = Path(path)
    if path.resolve().suffix != ".md" or path.stat().st_size > 1024 * 1024:
        raise ValueError("Only bounded Markdown instruction/reference files may be read")
    return path.read_text()


def instruction_graph(home):
    pending = [home / p for p in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".agents/global/shared.md", ".agents/global/codex.md")]
    result = {}
    while pending and len(result) < 64:
        path = pending.pop(0)
        name = normalize(path, home)
        if name in result:
            continue
        if not path.is_file():
            result[name] = {"status": "missing"}
            continue
        if not path.resolve().is_relative_to(home):
            result[name] = {"status": "external_not_read"}
            continue
        try:
            text = read_text(path)
            blocks = re.findall(r"<!-- claude-codex-workflow:begin -->(.*?)<!-- claude-codex-workflow:end -->", text, re.S)
            imports = []
            for target in re.findall(r"(?m)^@([^\s]+\.md)\s*$", text):
                target_path = home / target[2:] if target.startswith("~/") else path.parent / target
                target_path = target_path.resolve()
                imports.append(normalize(target_path, home) if target_path.is_relative_to(home) else "<EXTERNAL>")
                if target_path.is_relative_to(home):
                    pending.append(target_path)
            result[name] = {"status": "ok", "imports": sorted(imports), "managed_blocks": len(blocks),
                            "managed_digest": fingerprint([normalize(b, home, redact=False) for b in blocks]),
                            "other_digest": fingerprint(normalize(re.sub(r"<!-- claude-codex-workflow:begin -->.*?<!-- claude-codex-workflow:end -->", "", text, flags=re.S), home, redact=False))}
        except (OSError, ValueError):
            result[name] = {"status": "unreadable"}
    if pending:
        result["<LIMIT>"] = {"status": "import_graph_limit"}
    return result


def skills(home, source):
    owned, other = {}, []
    for root in (".claude/skills", ".agents/skills", ".codex/skills"):
        folder = home / root
        for entry in sorted(folder.glob("*/SKILL.md")):
            name = entry.parent.name
            record = {"name": normalize(name, home), "root": root}
            try:
                record["digest"] = fingerprint(normalize(read_text(entry), home, source=source, redact=False))
                refs = {}
                for ref in sorted((entry.parent / "references").rglob("*.md")):
                    refs[normalize(ref.relative_to(entry.parent), home)] = fingerprint(normalize(read_text(ref), home, source=source, redact=False))
                record["references"] = refs
                record["status"] = "ok"
            except (OSError, ValueError):
                record["status"] = "unreadable"
            if name in ROLES:
                owned[root + "/" + name] = record
            else:
                other.append(record)
    return {"framework": owned, "other": other}


def registered_hooks(settings, home):
    result = {}
    for event, rows in sorted(settings.get("hooks", {}).items()):
        found = []
        if not isinstance(rows, list):
            result[event] = [{"status": "invalid"}]
            continue
        for row in rows:
            for hook in row.get("hooks", []):
                record = {"type": hook.get("type", "unknown"), "matcher": normalize(row.get("matcher", ""), home),
                          "asyncRewake": bool(hook.get("asyncRewake")), "timeout": hook.get("timeout")}
                try:
                    argv = shlex.split(hook.get("command", ""))
                except ValueError:
                    argv = []
                if len(argv) == 3 and Path(argv[0]).name == "ai-work" and argv[1] == "hook" and argv[2] in {"start", "context", "guard", "watch"}:
                    record.update(owner="framework", action=argv[2], command="ai-work hook " + argv[2])
                else:
                    record.update(owner="other", config_digest=fingerprint(normalize(encoded(hook), home, redact=False)), injection="unknown_not_executed")
                found.append(record)
        result[normalize(event, home)] = sorted(found, key=encoded)
    return result


def minimal_env(home, state, source):
    return {"HOME": str(home), "CCW_HOME": str(state), "CODEX_HOME": str(home / ".codex"),
            "PATH": "/usr/bin:/bin", "PYTHONPATH": str(source / "src"),
            "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}


def run_probe(source, home, state):
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "_probe"],
                            env=minimal_env(home, state, source), capture_output=True, text=True, timeout=40)
    if result.returncode:
        return {"status": "failed", "output_suppressed": True}
    try:
        return json.loads(result.stdout)
    except ValueError:
        return {"status": "invalid_response", "output_suppressed": True}


def effective_summary(home, state=None):
    home = Path(home).expanduser().resolve()
    if state is None and home == Path.home().resolve():
        state = os.environ.get("CCW_HOME")
    state = Path(state).expanduser().resolve() if state else home / ".local/state/claude-codex-workflow"
    current = home / ".local/share/claude-codex-workflow/current"
    source = current.resolve()
    binary = home / ".local/bin/ai-work"
    launcher = {"status": "missing"}
    if binary.is_file():
        raw_launcher = binary.read_text()
        launcher = {"status": "ok" if "claude_codex_workflow.cli" in raw_launcher else "unmanaged",
                    "digest": fingerprint(normalize(raw_launcher.replace(sys.executable, "<PYTHON>"), home, state, source, redact=False)),
                    "executed": False}
    try:
        settings = json.loads((home / ".claude/settings.json").read_text())
        if not isinstance(settings, dict) or not isinstance(settings.get("hooks", {}), dict):
            raise ValueError("Invalid settings")
        hooks = registered_hooks(settings, home)
        settings_status = "ok"
    except (OSError, ValueError, TypeError, AttributeError):
        hooks, settings_status = {}, "unknown"
    probe = run_probe(source, home, state) if (source / "src/claude_codex_workflow/hooks.py").is_file() else {"status": "missing_installation"}
    rendered = probe.pop("hooks", {})
    for event, action in (("SessionStart", "start"), ("UserPromptSubmit", "context")):
        if not any(r.get("action") == action for r in hooks.get(event, [])):
            rendered[event] = {"status": "not_registered"}
    # Do not create a Manager on the real registry, run doctor (which resolves
    # native model/provider helpers), or read any database/transcript/auth file.
    runtime = {"status": "not_running"}
    if (state / "control.sock").is_socket():
        try:
            from .service import call
            info = call("runtime_info", root=state, autostart=False, timeout=2)
            runtime = {"status": "observed", **{k: info[k] for k in ("version", "daemon_current_matches", "atomic_idle_restart", "ephemeral_reconnect") if k in info}}
        except Exception:
            runtime = {"status": "unknown"}
    from .diagnostics import sandbox_exemptions
    sandbox = sandbox_exemptions(home)
    sandbox = {k: normalize(v, home, state, source) if isinstance(v, str) else
               [normalize(x, home, state, source) for x in v] if isinstance(v, list) else v
               for k, v in sandbox.items() if k not in {"sandbox_exemptions_inspection_error", "sandbox_exemptions_settings"}}
    return {"schema": SCHEMA, "launcher": launcher, "hooks": hooks, "settings_status": settings_status,
            "injections": rendered, "skills": skills(home, source), "entries": instruction_graph(home),
            "offline_doctor_and_task": probe, "runtime_info_read_only": runtime, "sandbox": sandbox,
            "home_bin_helpers": {name: (home / ".local/bin" / name).is_file() for name in ("agents-sync", "codex-tier")},
            "coverage": {"native_backend": "not_contacted", "provider_and_auth": "not_inspected_or_emitted", "custom_hooks": "not_executed",
                         "skill_roots": [".claude/skills", ".agents/skills", ".codex/skills"], "plugin_caches": "not_scanned"}}


def copy_source(source, destination):
    source = Path(source).resolve()
    for name in ("src", "skills", "docs", "rules", "templates", "pyproject.toml"):
        item = source / name
        if not item.exists():
            raise ValueError("Incomplete source tree")
        candidates = [item, *item.rglob("*")] if item.is_dir() else [item]
        if any(p.is_symlink() and (Path(os.readlink(p)).is_absolute() or not p.resolve().is_relative_to(source)) for p in candidates):
            raise ValueError("Out-of-tree source symlink; export a reviewed self-contained snapshot")
        if item.is_dir():
            shutil.copytree(item, destination / name, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(item, destination / name)


def clean_simulation(source, scanner=None):
    with tempfile.TemporaryDirectory(prefix="ccw-publication-") as temporary:
        root = Path(temporary); tree = root / "source"; tree.mkdir(); home = root / "home"; home.mkdir()
        copy_source(source, tree)
        state = home / ".local/state/claude-codex-workflow"
        env = minimal_env(home, state, tree)
        # Same preview/apply CLI as public SETUP, with no native endpoint or real
        # configuration available in this HOME. Trusted source only, not a sandbox.
        for apply in ([], ["--apply"]):
            completed = subprocess.run([sys.executable, "-m", "claude_codex_workflow.cli", "install", "--role", "both", *apply],
                                       cwd=tree, env=env, capture_output=True, timeout=60)
            if completed.returncode:
                raise ValueError("Temporary-HOME install failed; raw output suppressed")
        scan = {"status": "not_run"}
        if scanner:
            if not isinstance(scanner, list) or not scanner or any(not isinstance(x, str) for x in scanner):
                raise ValueError("Scanner must be a nonempty JSON argv list")
            try:
                run = subprocess.run([x.replace("{source}", str(tree)) for x in scanner], cwd=tree, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                scan = {"status": "passed" if run.returncode == 0 else "failed", "exit_code": run.returncode}
            except (OSError, subprocess.TimeoutExpired):
                scan = {"status": "unavailable_or_timeout"}
        return effective_summary(home, state), scan


def flatten(value, path=""):
    if isinstance(value, dict) and value:
        return {k: v for key, child in sorted(value.items()) for k, v in flatten(child, path + "/" + key.replace("~", "~0").replace("/", "~1")).items()}
    return {path: value}


def compare(clean, local, manifest):
    if clean.get("schema") != SCHEMA or local.get("schema") != SCHEMA:
        raise ValueError("Unsupported summary schema")
    if set(manifest) != {"schema", "differences"} or manifest.get("schema") != SCHEMA or not isinstance(manifest.get("differences"), list):
        raise ValueError("Unsupported overlay manifest")
    entries = {}
    for entry in manifest["differences"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "clean", "local", "category", "reason"} or not isinstance(entry["path"], str) or not entry["path"].startswith("/") or not isinstance(entry["reason"], str) or not entry["reason"].strip() or entry["category"] not in {"suspected_missing", "suspected_leakage_or_imposition"} or any(not isinstance(entry[k], str) or not re.fullmatch(r"[a-f0-9]{64}", entry[k]) for k in ("clean", "local")):
            raise ValueError("An overlay needs exact path/value digests, category and reason")
        if entry["path"] in entries:
            raise ValueError("Duplicate overlay path")
        entries[entry["path"]] = entry
    left, right = flatten(clean), flatten(local)
    differences = []
    for path in sorted(left.keys() | right.keys()):
        a, b = {"present": path in left, "value": left.get(path)}, {"present": path in right, "value": right.get(path)}
        if a == b:
            continue
        entry = entries.get(path)
        registered = bool(entry and entry["clean"] == fingerprint(a) and entry["local"] == fingerprint(b))
        missing = (not a["present"] or a["value"] is None or a["value"] is False and b["value"] is True
                   or a["value"] in ([], {}) and b["value"] not in ([], {})
                   or isinstance(a["value"], str) and isinstance(b["value"], str)
                   and a["value"] in {"missing", "not_running", "not_registered", "unknown"} and b["value"] in {"ok", "observed", "synthetic"})
        category = entry["category"] if registered else "suspected_missing" if missing else "suspected_leakage_or_imposition"
        differences.append({"path": path, "clean": fingerprint(a), "local": fingerprint(b), "category": category, "registered": registered})
    unknown = [side for side, value in (("clean", clean), ("local", local)) if value.get("offline_doctor_and_task", {}).get("status") != "ok" or value.get("settings_status") != "ok" or value.get("launcher", {}).get("status") != "ok" or value.get("runtime_info_read_only", {}).get("status") == "unknown" or any(r.get("status") != "ok" for r in value.get("skills", {}).get("framework", {}).values())]
    mismatch = [side for side, value in (("clean", clean), ("local", local)) if value.get("runtime_info_read_only", {}).get("status") == "observed" and value["runtime_info_read_only"].get("daemon_current_matches") is False]
    return {"schema": SCHEMA, "ok": not unknown and not mismatch and all(d["registered"] for d in differences), "unknown_sides": unknown, "runtime_mismatch_sides": mismatch,
            "differences": differences, "counts": {category: sum(d["category"] == category for d in differences)
                for category in ("suspected_missing", "suspected_leakage_or_imposition")},
            "groups": {category: [d["path"] for d in differences if d["category"] == category]
                       for category in ("suspected_missing", "suspected_leakage_or_imposition")},
            "unregistered": sum(not d["registered"] for d in differences), "unused_manifest_paths": sorted(entries.keys() - {d["path"] for d in differences})}


def probe():
    """Run only in a subprocess importing the selected installed source bundle."""
    from unittest.mock import patch
    from claude_codex_workflow import hooks, service
    from claude_codex_workflow.manager import Manager

    class Native:
        closed = False
        server_info = {"userAgent": "synthetic-native"}
        def __init__(self): self.threads = {}
        def close(self): self.closed = True
        def request(self, method, params):
            if method == "model/list":
                return {"data": [{"id": name, "model": name, "supportedReasoningEfforts": [{"reasoningEffort": effort} for effort in ("max", "xhigh")]} for name in ("gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra")]}
            if method == "thread/start":
                thread = {"id": "synthetic-worker", "cwd": params["cwd"], "ephemeral": params.get("ephemeral", False), "name": "", "status": {"type": "idle"}, "turns": [],
                          "model": params['model'], "reasoningEffort": params['config']['model_reasoning_effort']}
                self.threads[thread["id"]] = thread
                return {"thread": thread}
            thread = self.threads[params["threadId"]]
            if method == "thread/name/set": thread["name"] = params["name"]; return {}
            if method in {"thread/read", "thread/resume"}: return {"thread": thread}
            if method == "thread/turns/list": return {"data": list(reversed(thread["turns"]))}
            if method == "turn/start":
                turn = {"id": "synthetic-turn", "status": "inProgress", "items": []}
                thread["turns"].append(turn); thread["status"] = {"type": "active"}; return {"turn": turn}
            raise ValueError("Unsupported synthetic native request")

    with tempfile.TemporaryDirectory(prefix="ccw-probe-") as temporary:
        root = Path(temporary); project = root / "project"; project.mkdir()
        (project / "AGENTS.md").write_text("Synthetic project. No external actions.\n")
        fake = Native(); manager = Manager(root / "registry", client=fake)
        try:
            resolver = manager.tier
            def synthetic_tier(tier):
                with patch("shutil.which", return_value=None):
                    return resolver(tier)
            manager.tier = synthetic_tier
            doctor = service.dispatch(manager, {"operation": "doctor", "params": {}})
            supports_sandbox_advice = "sandbox_exemptions_status" in doctor
            doctor = {k: doctor[k] for k in ("version", "daemon_current_matches", "atomic_idle_restart", "ephemeral_reconnect", "tiers") if k in doctor}
            doctor["installed_sandbox_advice_supported"] = supports_sandbox_advice
            manager.register_router("synthetic-router", "Demo", str(project))
            opened = manager.open("synthetic-router", "Demo", str(project), "Work", stream="synthetic")
            task = manager.send(opened["worker"]["id"], "synthetic-router", "Synthetic task", "synthetic authorization", opened["sync"]["sync_token"])
            manager._dispatch(manager.store.task(task["task_id"]))
            thread = fake.threads[opened["worker"]["id"]]
            thread["turns"][-1].update(status="completed", items=[{"type": "agentMessage", "phase": "final_answer", "text": "Synthetic result"}])
            thread["status"] = {"type": "idle"}; manager.reconcile(manager.store.worker(thread["id"]))
            state = manager.store.task(task["task_id"])["state"]
            worker = {"id": "synthetic-worker", "name": "Worker_Demo_Work", "mode": "automatic", "needs_repair": False, "unread": {"state": "unread", "needs_refresh": True}}
            registration = {"project_root": str(project)}; roster = {"workers": [worker], "inactive_count": 1}
            def call(operation, params):
                return {"router": registration, "list": roster if params.get("summary") else [worker],
                        "inbox": [{"id": "synthetic-task", "state": "READY"}], "takeover": {"takeovers": []},
                        "context": {"registration": registration, "roster": roster, "inbox": [{"id": "synthetic-task", "state": "READY"}], "takeovers": []}}[operation]
            rendered = {}
            for event, start in (("SessionStart", True), ("UserPromptSubmit", False)):
                with patch.object(hooks, "call", side_effect=call), patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project), "CLAUDE_ENV_FILE": ""}), contextlib.redirect_stdout(io.StringIO()) as output:
                    hooks.context({"session_id": "synthetic-router", "cwd": str(project)}, start=start)
                context = json.loads(output.getvalue())["hookSpecificOutput"]["additionalContext"]
                bundle = Path(hooks.__file__).resolve().parents[2]
                rendered[event] = {"status": "synthetic", "text": normalize(context, Path.home(), source=bundle, project=project),
                                   "digest": fingerprint(normalize(context, Path.home(), source=bundle, project=project, redact=False))}
            print(encoded({"status": "ok" if state == "READY" else "failed", "doctor": doctor,
                           "tier_resolution": "synthetic_catalog_without_instance_helper",
                           "synthetic_task": {"state": state, "real_model_calls": 0}, "hooks": rendered}))
        finally:
            manager.close()


def write_json(path, value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if path:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as stream: stream.write(text)
    else:
        print(text, end="")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("_probe")
    for command in ("summary", "simulate", "compare"):
        p = sub.add_parser(command); p.add_argument("--output")
        if command in {"summary", "simulate"}:
            p.add_argument("--home", type=Path, default=Path.home()); p.add_argument("--ccw-home", type=Path)
        if command == "simulate":
            p.add_argument("--source", type=Path, required=True); p.add_argument("--manifest", type=Path, required=True)
            p.add_argument("--scanner-command", help="JSON argv list; {source} is the temporary reviewed source copy. No shell.")
        if command == "compare":
            p.add_argument("--clean", type=Path, required=True); p.add_argument("--local", type=Path, required=True); p.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "_probe":
        probe(); return 0
    if args.command == "summary":
        report = effective_summary(args.home, args.ccw_home)
    elif args.command == "compare":
        report = compare(json.loads(args.clean.read_text()), json.loads(args.local.read_text()), json.loads(args.manifest.read_text()))
    else:
        clean, scanner = clean_simulation(args.source, json.loads(args.scanner_command) if args.scanner_command else None)
        local = effective_summary(args.home, args.ccw_home)
        report = {"clean": clean, "local": local, "comparison": compare(clean, local, json.loads(args.manifest.read_text())),
                  "secret_scanner": scanner, "scanner_scope": "copied_install_inputs_only_not_git_history",
                  "complete_secret_detection_guaranteed": False,
                  "scanner_discovery": {name: shutil.which(name) is not None for name in SCANNERS}}
        report["ok"] = report["comparison"]["ok"] and scanner["status"] in {"passed", "not_run"}
    write_json(args.output, report)
    return 0 if report.get("ok", report.get("offline_doctor_and_task", {}).get("status") == "ok") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never echo failed command output, config fragments or exception text.
        print(encoded({"schema": SCHEMA, "ok": False, "status": "failed", "error_type": type(error).__name__, "raw_output_suppressed": True}))
        raise SystemExit(2)
