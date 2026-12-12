import copy
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from claude_codex_workflow import publication as p


def valid():
    return {"schema": 1, "launcher": {"status": "ok"}, "settings_status": "ok", "offline_doctor_and_task": {"status": "ok"}}


class PublicationTests(unittest.TestCase):
    def test_unregistered_differences_fail_both_directions_and_fingerprints_are_exact(self):
        clean, local = valid(), valid()
        clean["unwanted_default"] = True
        local["needed_capability"] = True
        result = p.compare(clean, local, {"schema": 1, "differences": []})
        self.assertFalse(result["ok"])
        self.assertEqual(result["unregistered"], 2)
        self.assertEqual(result["counts"], {"suspected_missing": 1, "suspected_leakage_or_imposition": 1})
        manifest = {"schema": 1, "differences": [{k: d[k] for k in ("path", "clean", "local", "category")} | {"reason": "Reviewed synthetic instance adaptation"} for d in result["differences"]]}
        self.assertTrue(p.compare(clean, local, manifest)["ok"])
        local["needed_capability"] = "changed again"
        self.assertFalse(p.compare(clean, local, manifest)["ok"])

    def test_bad_manifests_schemas_and_unknown_observations_never_pass(self):
        for manifest in ({}, {"schema": 1, "differences": [{"path": "*"}]}):
            with self.assertRaises(ValueError): p.compare(valid(), valid(), manifest)
        unknown = valid(); unknown["offline_doctor_and_task"]["status"] = "failed"
        self.assertFalse(p.compare(unknown, unknown, {"schema": 1, "differences": []})["ok"])
        changed = valid(); changed["schema"] = 2
        with self.assertRaises(ValueError): p.compare(changed, changed, {"schema": 1, "differences": []})
        mismatch = valid(); mismatch["runtime_info_read_only"] = {"status": "observed", "daemon_current_matches": False}
        self.assertFalse(p.compare(mismatch, mismatch, {"schema": 1, "differences": []})["ok"])

    def test_summary_ignores_secrets_and_does_not_execute_custom_hooks_or_modify_inputs(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root); (home / ".claude").mkdir(); (home / ".codex").mkdir()
            settings = home / ".claude/settings.json"
            settings.write_text(json.dumps({"env": {"API_KEY": "DO_NOT_OUTPUT_SECRET"}, "provider": "DO_NOT_READ_PROVIDER",
                "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "touch /DO_NOT_EXECUTE_SECRET"}]}]}, "sandbox": {"excludedCommands": []}}))
            auth = home / ".codex/auth.json"; auth.write_text("AUTH_CONTENT_MUST_NOT_BE_READ")
            transcript = home / ".codex/conversation.jsonl"; transcript.write_text("REAL_DIALOGUE_MUST_NOT_BE_READ")
            before = {x: x.read_bytes() for x in [settings, auth, transcript]}
            original = Path.read_text
            def guarded(path, *args, **kwargs):
                if path in {auth, transcript}: raise AssertionError("No auth or conversation reads")
                return original(path, *args, **kwargs)
            with patch.object(Path, "read_text", guarded), patch.object(p, "run_probe", side_effect=AssertionError("No installed source")):
                report = p.effective_summary(home)
            text = json.dumps(report)
            for secret in ("DO_NOT_OUTPUT_SECRET", "DO_NOT_EXECUTE_SECRET", "AUTH_CONTENT", "REAL_DIALOGUE", "DO_NOT_READ_PROVIDER"):
                self.assertNotIn(secret, text)
            self.assertEqual(before, {x: x.read_bytes() for x in before})
            self.assertEqual(report["hooks"]["SessionStart"][0]["injection"], "unknown_not_executed")

    def test_import_graph_redacts_body_and_follows_only_home_markdown(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root); (home / ".claude").mkdir(); (home / ".agents").mkdir()
            (home / ".claude/CLAUDE.md").write_text("@~/.agents/shared.md\nPRIVATE_CONVERSATION\n")
            (home / ".agents/shared.md").write_text("Synthetic rules\n")
            graph = p.instruction_graph(home)
            self.assertIn("<HOME>/.agents/shared.md", graph)
            self.assertNotIn("PRIVATE_CONVERSATION", json.dumps(graph))

    def test_redaction_does_not_hide_secret_changes_from_fingerprint_comparison(self):
        def hooks(value):
            return p.registered_hooks({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo sk-" + value * 30}]}]}}, Path("/synthetic"))
        a, b = hooks("A"), hooks("B")
        self.assertNotEqual(a, b)
        self.assertNotIn("sk-" + "A" * 30, json.dumps(a))

    def test_out_of_tree_source_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root); source = root / "source"; source.mkdir(); destination = root / "target"; destination.mkdir()
            (source / "src").symlink_to(root.parent)
            with self.assertRaises(ValueError): p.copy_source(source, destination)

    def test_output_is_private_and_never_overwrites_an_existing_file(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "report.json"
            p.write_json(target, {"synthetic": True})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError): p.write_json(target, {})

    def test_normalized_summary_and_comparison_are_stable(self):
        self.assertEqual(p.normalize("/temporary/operator/.claude", Path("/temporary/operator")), "<HOME>/.claude")
        a = valid(); b = copy.deepcopy(a)
        self.assertEqual(p.encoded(p.compare(a, b, {"schema": 1, "differences": []})), p.encoded(p.compare(a, b, {"schema": 1, "differences": []})))

    def test_ccw_home_environment_is_respected_only_for_current_home(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root); custom = home / "custom-state"
            with patch.dict("os.environ", {"HOME": str(home), "CCW_HOME": str(custom)}), \
                    patch.object(Path, "is_socket", return_value=True), \
                    patch("claude_codex_workflow.service.call", return_value={}) as call:
                p.effective_summary(home)
                self.assertEqual(call.call_args.kwargs["root"], custom)
                other = home / "other-home"; other.mkdir()
                p.effective_summary(other)
                self.assertEqual(call.call_args.kwargs["root"], other / ".local/state/claude-codex-workflow")

    def test_clean_install_hook_render_doctor_and_synthetic_task_are_offline(self):
        source = Path(__file__).resolve().parents[1]
        first, scanner = p.clean_simulation(source)
        second, _ = p.clean_simulation(source)
        self.assertEqual(first, second)
        self.assertEqual(first["offline_doctor_and_task"]["status"], "ok")
        self.assertEqual(first["offline_doctor_and_task"]["synthetic_task"]["state"], "READY")
        self.assertEqual(first["offline_doctor_and_task"]["synthetic_task"]["real_model_calls"], 0)
        self.assertIn("you are the Router", first["injections"]["SessionStart"]["text"])
        self.assertNotIn("you are the Router", first["injections"]["UserPromptSubmit"]["text"])
        self.assertEqual(scanner["status"], "not_run")

    def test_corrupt_settings_and_broken_framework_reference_are_unknown_not_success(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root); (home / ".claude").mkdir()
            (home / ".claude/settings.json").write_text("not JSON")
            report = p.effective_summary(home)
            self.assertEqual(report["settings_status"], "unknown")
            self.assertFalse(p.compare(report, report, {"schema": 1, "differences": []})["ok"])
            folder = home / ".claude/skills/claude-codex-router"; folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("Synthetic skill")
            refs = folder / "references"; refs.mkdir(); (refs / "auth.md").symlink_to(home / "credentials.json")
            inventory = p.skills(home, home)
            self.assertEqual(inventory["framework"][".claude/skills/claude-codex-router"]["status"], "unreadable")

    def test_optional_scanner_argv_no_shell_no_raw_findings_and_failed_scans_fail(self):
        source = Path(__file__).resolve().parents[1]
        _, report = p.clean_simulation(source, [sys.executable, "-c", "print('SECRET_SCANNER_FINDING');raise SystemExit(7)"])
        self.assertEqual(report, {"status": "failed", "exit_code": 7})
        self.assertNotIn("SECRET_SCANNER_FINDING", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
