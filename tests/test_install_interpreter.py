import contextlib
import io
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_codex_workflow.cli import main
from claude_codex_workflow.install import install, uninstall


class InstallInterpreterTests(unittest.TestCase):
    def launcher(self, home, python):
        path = home / ".local/bin/ai-work"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nexec ' + shlex.quote(str(python)) + ' -m claude_codex_workflow.cli "$@"\n')
        path.chmod(0o755)
        return path

    def test_first_install_defaults_to_system_python_not_installers_conda(self):
        with tempfile.TemporaryDirectory() as temp, patch("sys.executable", "/synthetic/conda/bin/python"), \
                patch("claude_codex_workflow.install.subprocess.run", return_value=subprocess.CompletedProcess([], 0, '[3, 12, 0]', '')):
            result = install(Path(temp), "worker")
        self.assertEqual(result["launcher_interpreter"], "/usr/bin/python3")
        self.assertIsNone(result["previous_launcher_interpreter"])
        self.assertTrue(result["launcher_interpreter_changed"])
        self.assertEqual(result["launcher_interpreter_source"], "system_default")

    def test_reinstall_preserves_existing_python_and_is_idempotent(self):
        python = sys.executable
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = self.launcher(home, python)
            with patch("sys.executable", "/synthetic/other-environment/python"):
                result = install(home, "worker", True)
                self.assertEqual(result["launcher_interpreter"], python)
                self.assertEqual(result["previous_launcher_interpreter"], python)
                self.assertFalse(result["launcher_interpreter_changed"])
                self.assertEqual(result["launcher_interpreter_source"], "existing_launcher")
                self.assertIn('exec ' + shlex.quote(python) + ' -m', path.read_text())
                self.assertTrue(install(home, "worker", True)["unchanged"])

    def test_explicit_override_is_reported_and_rollback_restores_old_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = self.launcher(home, sys.executable)
            original = path.read_bytes()
            chosen = home / "selected-python"; chosen.symlink_to(sys.executable)
            preview = install(home, "worker", python_executable=chosen)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(preview["launcher_interpreter"], str(chosen))
            self.assertTrue(preview["launcher_interpreter_changed"])
            self.assertEqual(preview["launcher_interpreter_source"], "explicit")
            applied = install(home, "worker", True, python_executable=chosen)
            self.assertEqual(applied["launcher_interpreter"], preview["launcher_interpreter"])
            uninstall(home, True)
            self.assertEqual(path.read_bytes(), original)

    def test_quoted_interpreter_path_with_spaces_survives_reinstall(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            python = home / "Python tools/python3"; python.parent.mkdir(); python.symlink_to(sys.executable)
            path = self.launcher(home, python)
            result = install(home, "worker", True)
            self.assertEqual(result["launcher_interpreter"], str(python))
            line = next(line for line in path.read_text().splitlines() if line.startswith("exec "))
            self.assertEqual(shlex.split(line)[1], str(python))

    def test_unknown_existing_launcher_requires_explicit_choice_before_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = self.launcher(home, sys.executable)
            path.write_text('#!/bin/sh\nexec "$CUSTOM_PYTHON" -m claude_codex_workflow.cli "$@"\n')
            original = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "--python"):
                install(home, "worker", True)
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse((home / ".local/share/claude-codex-workflow").exists())

    def test_invalid_or_unsupported_explicit_python_is_refused_before_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            for python in ("relative-python", home / "missing-python"):
                with self.subTest(python=python), self.assertRaises(ValueError):
                    install(home, "worker", True, python_executable=python)
            with patch("claude_codex_workflow.install.subprocess.run", return_value=subprocess.CompletedProcess([], 0, '[3, 10, 0]', '')):
                with self.assertRaisesRegex(ValueError, "3.11|--python"):
                    install(home, "worker", True, python_executable=sys.executable)
            self.assertFalse((home / ".local/share/claude-codex-workflow").exists())

    def test_cli_passes_explicit_interpreter_to_preview(self):
        with tempfile.TemporaryDirectory() as temp, patch("claude_codex_workflow.install.install", return_value={}) as installer, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["install", "--home", temp, "--role", "worker", "--python", sys.executable]), 0)
        self.assertEqual(installer.call_args.kwargs["python_executable"], Path(sys.executable))
        self.assertFalse(installer.call_args.kwargs["apply"])
