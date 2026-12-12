import errno
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_codex_workflow import service, workspaces
from claude_codex_workflow.store import Store


class WorkspaceCleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.repo = root / "repo with spaces"
        self.repo.mkdir()
        workspaces.git(self.repo, "init", "-q")
        self.write(self.repo, ".gitignore", b".cache/\n.pytest_cache/\n")
        self.write(self.repo, "tracked", b"base")
        workspaces.git(self.repo, "add", ".")
        self.commit(self.repo, "base")
        self.store = Store(root / "state")
        self.addCleanup(self.store.db.close)
        resource, tree = workspaces.prepare(self.store, "router", self.repo)
        self.row = self.store.one("SELECT * FROM workspaces WHERE id=?", (resource,))
        self.tree = Path(tree)

    @staticmethod
    def write(root, relative, data=b"file"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    @staticmethod
    def commit(repo, message):
        workspaces.git(repo, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
                       "commit", "-qm", message)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_empty_claude_sandbox_fd_does_not_block_git_remove_without_force(self):
        bookkeeping = self.tree / ".claude/.cc-writes"
        bookkeeping.mkdir(parents=True)
        fd = os.open(bookkeeping, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        git = workspaces.git

        def check_remove(repo, *args, **kwargs):
            if args[:2] == ("worktree", "remove"):
                self.assertEqual(args, ("worktree", "remove", str(self.tree)))
                self.assertTrue(bookkeeping.is_dir())
            return git(repo, *args, **kwargs)

        with patch.object(workspaces, "git", side_effect=check_remove):
            result = workspaces.remove(self.store, self.row)
        self.assertEqual(result["state"], "CLEANED")
        self.assertFalse(self.tree.exists())
        self.assertNotIn(str(self.tree), workspaces.git(self.repo, "worktree", "list", "--porcelain"))
        self.assertEqual(workspaces.git(self.repo, "rev-parse", self.row["branch"]), self.row["base"])

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_deleted_claude_bookkeeping_directory_fd_allows_cleanup(self):
        bookkeeping = self.tree / ".claude/.cc-writes"
        bookkeeping.mkdir(parents=True)
        fd = os.open(bookkeeping, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        bookkeeping.rmdir()
        self.assertEqual(os.readlink(f"/proc/self/fd/{fd}"), str(bookkeeping) + " (deleted)")
        self.assertEqual(os.fstat(fd).st_nlink, 0)

        result = workspaces.remove(self.store, self.row)
        self.assertEqual(result["state"], "CLEANED")
        self.assertFalse(self.tree.exists())

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_deleted_regular_file_at_bookkeeping_path_still_blocks(self):
        path = self.write(self.tree, ".claude/.cc-writes")
        with path.open("rb") as handle:
            path.unlink()
            self.assertEqual(os.fstat(handle.fileno()).st_nlink, 0)
            with self.assertRaises(ValueError) as caught:
                workspaces.remove(self.store, self.row)
            self.assertIn(str(path) + " (deleted)", str(caught.exception))

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_directory_literally_named_cc_writes_deleted_still_blocks(self):
        path = self.tree / ".claude/.cc-writes (deleted)"
        path.mkdir(parents=True)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.assertEqual(os.readlink(f"/proc/self/fd/{fd}"), str(path))
        self.assertGreater(os.fstat(fd).st_nlink, 0)

        with self.assertRaises(ValueError) as caught:
            workspaces.remove(self.store, self.row)
        self.assertIn(str(path), str(caught.exception))

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_deleted_bookkeeping_directory_as_cwd_still_blocks(self):
        path = self.tree / ".claude/.cc-writes"
        path.mkdir(parents=True)
        with subprocess.Popen(
            [sys.executable, "-c", "import time\nprint('ready', flush=True)\ntime.sleep(60)"],
            cwd=path, stdout=subprocess.PIPE, text=True,
        ) as child:
            try:
                self.assertEqual(child.stdout.readline(), "ready\n")
                path.rmdir()
                with self.assertRaises(ValueError) as caught:
                    workspaces.remove(self.store, self.row)
                self.assertIn(str(child.pid), str(caught.exception))
                self.assertIn(str(path) + " (deleted)", str(caught.exception))
            finally:
                child.terminate()
                child.wait(timeout=10)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_cwd_and_non_bookkeeping_fds_still_block_with_process_details(self):
        directory = self.tree / ".cc-writes"
        directory.mkdir()
        comm = Path("/proc/self/comm").read_text().strip()
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaises(ValueError) as caught:
                workspaces.remove(self.store, self.row)
            for detail in (str(os.getpid()), comm, str(directory)):
                self.assertIn(detail, str(caught.exception))
        finally:
            os.close(fd)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=self.tree)
        try:
            self.assertIn({"pid": str(child.pid), "name": Path(f"/proc/{child.pid}/comm").read_text().strip(),
                           "path": str(self.tree)}, workspaces.users_of(self.tree))
        finally:
            child.terminate()
            child.wait(timeout=10)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "requires procfs")
    def test_nonempty_claude_sandbox_directory_and_file_named_cc_writes_block(self):
        path = self.write(self.tree, ".claude/.cc-writes/entry").parent
        for target in (path, path / "entry"):
            with self.subTest(target=target):
                fd = os.open(target, os.O_RDONLY)
                try:
                    self.assertIn(str(target), str(workspaces.users_of(self.tree)))
                finally:
                    os.close(fd)
        (path / "entry").unlink()
        path.rmdir()
        path.write_bytes(b"regular file")
        with path.open("rb"):
            self.assertIn(str(path), str(workspaces.users_of(self.tree)))

    def test_nonempty_bookkeeping_blocks_even_when_git_reports_no_files(self):
        path = self.tree / ".claude/.cc-writes"
        (path / "empty-child").mkdir(parents=True)
        self.assertEqual(workspaces.git(self.tree, "status", "--porcelain", "--ignored"), "")
        with self.assertRaisesRegex(ValueError, r"\.claude/\.cc-writes"):
            workspaces.remove(self.store, self.row)
        self.assertTrue(path.is_dir())

    def test_cleanup_removes_regenerable_cache_files_and_integrated_copies(self):
        cache_paths = ("pkg/__pycache__/x.pyc", ".pytest_cache/v/cache/nodeids",
                       ".mypy_cache/db.json", ".ruff_cache/sub/file")
        for relative in cache_paths:
            self.write(self.tree, relative)
        copies = ("deliverables/说明 \n.md", "deliverables/nested/result.bin", ".cache/integrated.bin")
        for relative in copies:
            self.write(self.tree, relative, b"\0artifact")
            self.write(self.repo, relative, b"\0artifact")
        result = workspaces.remove(self.store, self.row)
        self.assertEqual(result["removed_regenerable"], len(cache_paths))
        self.assertEqual(result["removed_integrated_copies"]["count"], len(copies))
        self.assertCountEqual(result["removed_integrated_copies"]["paths"], copies)
        self.assertFalse(self.tree.exists())
        for relative in copies:
            self.assertEqual((self.repo / relative).read_bytes(), b"\0artifact")

    def test_refuses_unique_modified_ignored_and_tracked_artifacts_without_deleting_cache(self):
        cache = self.write(self.tree, ".pytest_cache/v/cache/nodeids")
        blockers = ("added", "differing", ".cache/x", "tracked")
        for relative in blockers:
            self.write(self.tree, relative, b"unsaved")
        self.write(self.repo, "differing", b"another version")
        self.write(self.repo, "tracked", b"unsaved")
        for discard in (False, True):
            with self.subTest(discard=discard), self.assertRaises(ValueError) as caught:
                workspaces.remove(self.store, self.row, discard=discard)
            message = str(caught.exception)
            self.assertIn("4 blocking paths", message)
            self.assertIn("preserve/integrate", message)
            for relative in blockers:
                self.assertIn(relative, message)
                self.assertEqual((self.tree / relative).read_bytes(), b"unsaved")
            self.assertTrue(cache.is_file())

    def test_blocking_paths_are_bounded(self):
        for number in range(12):
            self.write(self.tree, f"artifact-{number:02d}")
        with self.assertRaises(ValueError) as caught:
            workspaces.remove(self.store, self.row, discard=True)
        message = str(caught.exception)
        self.assertIn("12 blocking paths", message)
        self.assertIn("artifact-09", message)
        self.assertNotIn("artifact-10", message)

    def test_identical_copy_never_follows_symlinks_in_either_checkout(self):
        origin = self.write(self.repo, "actual")
        self.write(self.repo, "link-in-temp")
        (self.tree / "link-in-temp").symlink_to(origin)
        (self.repo / "link-in-source").symlink_to(origin)
        self.write(self.tree, "link-in-source")
        self.write(self.repo, "elsewhere/artifact")
        (self.repo / "linked-parent").symlink_to(self.repo / "elsewhere", target_is_directory=True)
        self.write(self.tree, "linked-parent/artifact")
        with self.assertRaises(ValueError) as caught:
            workspaces.remove(self.store, self.row, discard=True)
        for relative in ("link-in-temp", "link-in-source", "linked-parent/artifact"):
            self.assertIn(relative, str(caught.exception))
        self.assertTrue((self.tree / "link-in-temp").is_symlink())
        self.assertEqual(origin.read_bytes(), b"file")

    def test_unintegrated_commit_refuses_cleanup_before_unlinking_disposables(self):
        self.write(self.tree, "tracked", b"new commit")
        workspaces.git(self.tree, "add", "tracked")
        self.commit(self.tree, "temp changes")
        cache = self.write(self.tree, "pkg/__pycache__/x.pyc")
        with self.assertRaisesRegex(ValueError, "not integrated"):
            workspaces.remove(self.store, self.row)
        self.assertTrue(cache.is_file())
        result = workspaces.remove(self.store, self.row, discard=True)
        self.assertEqual(result["unmerged_commits"], 1)
        self.assertEqual(result["removed_regenerable"], 1)

    def test_newly_staged_cache_is_preserved_if_status_changes_during_integration_check(self):
        self.write(self.tree, "tracked", b"new commit")
        workspaces.git(self.tree, "add", "tracked")
        self.commit(self.tree, "temp changes")
        workspaces.git(self.repo, "merge", "--ff-only", self.row["branch"])
        cache = self.write(self.tree, "pkg/__pycache__/x.pyc")
        run = subprocess.run

        def stage_at_integration_check(args, **kwargs):
            if "merge-base" in args:
                workspaces.git(self.tree, "add", "-f", str(cache))
            return run(args, **kwargs)

        with patch.object(workspaces.subprocess, "run", side_effect=stage_at_integration_check):
            with self.assertRaisesRegex(ValueError, "status changed"):
                workspaces.remove(self.store, self.row)
        self.assertTrue(cache.is_file())

    def test_branch_error_reports_expected_branch_current_head_and_checkout_command(self):
        for checkout, head in (("-b", "different-branch"), ("--detach", self.row["base"])):
            workspaces.git(self.tree, "checkout", checkout, head)
            with self.subTest(head=head), self.assertRaises(ValueError) as caught:
                workspaces.verified(self.row)
            message = str(caught.exception)
            branch = self.row["branch"]
            for detail in (branch, head, f"git -C {shlex.quote(str(self.tree))} checkout {branch}"):
                self.assertIn(detail, message)


def test_coordinator_connect_permission_error_explains_standalone_command():
    with patch.object(service.socket, "socket") as new_socket:
        client = new_socket.return_value
        client.connect.side_effect = PermissionError(errno.EPERM, "Operation not permitted")
        with unittest.TestCase().assertRaises(RuntimeError) as caught:
            service.call("workspace", root="/synthetic")
        assert str(caught.exception) == (
            "Cannot reach the coordinator socket (Operation not permitted). Inside Claude's sandbox, "
            "run ai-work as a standalone command (no pipes, &&, ; or $(…)) so its sandbox exemption applies."
        )
        client.close.assert_called_once()
        client.sendall.assert_not_called()
