"""Owned temporary checkouts. No native session or project identity lives here."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .paths import worktree_root


CACHE_COMPONENTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def git(repo, *args, raw=False):
    output = subprocess.check_output(["git", "-C", str(repo), *args], text=not raw,
                                     stderr=subprocess.PIPE, timeout=30)
    return output if raw else output.strip()


def namespace(project):
    path = Path(project) / ".claude/cc-codex-super-agent"
    if path.resolve() != path:
        raise ValueError("Project resource namespace must not contain symlinks")
    return path


def prepare(store, router, project, repo=None, base=None):
    project = Path(project).resolve(strict=True)
    selected = Path(repo or project).expanduser().resolve(strict=True)
    if not selected.is_relative_to(project):
        raise ValueError("A temp repository must belong to the Router project")
    root = worktree_root(selected)
    if root is None:
        raise ValueError("Worktree isolation requires a Git repository")
    if selected != root and selected != project:
        raise ValueError("Select an actual repository root, not an arbitrary execution directory")
    area = namespace(project)
    area.mkdir(parents=True, exist_ok=True, mode=0o700)
    area.chmod(0o700)
    common = Path(git(root, "rev-parse", "--git-common-dir"))
    common = (root / common).resolve()
    outer = worktree_root(project)
    exclude_root = outer if outer and area.is_relative_to(outer) else root
    exclude_common = (exclude_root / git(exclude_root, "rev-parse", "--git-common-dir")).resolve()
    exclude = exclude_common / "info/exclude"
    pattern = "/" + area.relative_to(exclude_root).as_posix() + "/" if area.is_relative_to(exclude_root) else None
    # Local exclusion only; never replace the user's tracked .gitignore.
    old = exclude.read_text() if exclude.exists() else ""
    if pattern and pattern not in old.splitlines():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a") as f:
            f.write("\n# cc-codex-super-agent project resources\n" + pattern + "\n")
    dirty = bool(git(root, "status", "--porcelain", "--untracked-files=normal"))
    if dirty and base is None:
        raise ValueError("Source checkout has changes; choose an explicit committed --base (no stash/copy is automatic)")
    revision = git(root, "rev-parse", "--verify", "--end-of-options", (base or "HEAD") + "^{commit}")
    key = hashlib.sha256(str(common).encode()).hexdigest()[:12]
    resource = str(uuid.uuid4())
    path = area / "worktrees" / key / resource
    if path.resolve() != path:
        raise ValueError("Managed worktree parent must not contain symlinks")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    branch = "ccw/temp-" + resource
    store.execute("INSERT INTO workspaces VALUES(?,?,?,?,?,?,?,?,NULL,?)",
                  (resource, router, str(project), str(root), str(path), branch, revision, "PREPARING", time.time()))
    # Record first: failed/uncertain preparation is inspectable, never blindly retried.
    git(root, "worktree", "add", "-b", branch, str(path), revision)
    store.execute("UPDATE workspaces SET state='PREPARED' WHERE id=?", (resource,))
    manifest = area / "receipts" / (resource + ".json")
    manifest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest.write_text(json.dumps({"id": resource, "project_root": str(project), "repo": str(root),
                                    "path": str(path), "branch": branch, "base": revision,
                                    "dirty_source": dirty}, indent=2) + "\n")
    manifest.chmod(0o600)
    execution = path / selected.relative_to(root)
    if not execution.is_dir():
        raise ValueError("Selected project directory is absent from the committed base; prepared resource retained")
    return resource, str(execution)


def verified(row):
    path = Path(row["path"])
    area = namespace(Path(row["project_root"]))
    if not path.is_relative_to(area / "worktrees") or path.resolve() != path:
        raise ValueError("Worktree ownership path changed")
    if worktree_root(path) != path:
        raise ValueError("Managed checkout is missing or its Git root changed")
    common = (path / git(path, "rev-parse", "--git-common-dir")).resolve()
    expected = (Path(row["repo"]) / git(row["repo"], "rev-parse", "--git-common-dir")).resolve()
    if common != expected:
        raise ValueError("Worktree repository identity changed")
    branch = row["branch"]
    current = git(path, "rev-parse", "--symbolic-full-name", "HEAD")
    if current != "refs/heads/" + branch:
        head = current.removeprefix("refs/heads/")
        if current == "HEAD":
            head = f"detached at {git(path, 'rev-parse', 'HEAD')}"
        checkout = f"git -C {shlex.quote(str(path))} checkout {shlex.quote(branch)}"
        raise ValueError(f"Worktree branch identity changed: expected {branch}, current HEAD is {head}. Run {checkout}")
    return path


def _status(path):
    # With rename detection disabled, every record has exactly one path.
    return git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored", "--no-renames",
               raw=True)


def _display(path):
    return os.fsencode(path).decode("utf-8", errors="backslashreplace")


@contextmanager
def _directory_fd(path):
    """Anchor reads and unlink to actual directories, including checkout ancestors."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _same_contents(name, temp_fd, source_fd):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if not stat.S_ISREG(os.stat(name, dir_fd=source_fd, follow_symlinks=False).st_mode):
        return False
    with (
        os.fdopen(os.open(name, flags, dir_fd=temp_fd), "rb") as temp_file,
        os.fdopen(os.open(name, flags, dir_fd=source_fd), "rb") as source_file,
    ):
        temp_stat, source_stat = (os.fstat(f.fileno()) for f in (temp_file, source_file))
        if not all(stat.S_ISREG(s.st_mode) for s in (temp_stat, source_stat)) or temp_stat.st_size != source_stat.st_size:
            return False
        while chunk := temp_file.read(1024 * 1024):
            if chunk != source_file.read(len(chunk)):
                return False
        # Confirm that the same files are still present and neither changed while reading.
        for before, dir_fd in ((temp_stat, temp_fd), (source_stat, source_fd)):
            after = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            if not os.path.samestat(before, after) or (before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                after.st_mtime_ns, after.st_ctime_ns, after.st_size
            ):
                return False
        return True


def _disposable(path, repo, relative, *, remove=False):
    if any(pair == (".claude", ".cc-writes") for pair in zip(relative.parts, relative.parts[1:])):
        return None  # Nonempty sandbox bookkeeping is not covered by the FD exception.
    name = relative.name
    try:
        with _directory_fd(path / relative.parent) as temp_fd:
            mode = os.stat(name, dir_fd=temp_fd, follow_symlinks=False).st_mode
            if CACHE_COMPONENTS.intersection(relative.parts) and (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                kind = "regenerable"
            elif stat.S_ISREG(mode):
                with _directory_fd(repo / relative.parent) as source_fd:
                    if not _same_contents(name, temp_fd, source_fd):
                        return None
                kind = "integrated_copy"
            else:
                return None
            if remove:
                os.unlink(name, dir_fd=temp_fd)
            return kind
    except OSError:
        return None


def remove(store, row, *, discard=False):
    path = verified(row)
    busy = users_of(path)
    if busy:
        raise ValueError("Worktree still has processes/open files: " + str(busy[:8]))
    repo = Path(row["repo"])
    original_status = _status(path)
    disposable, blockers = [], []
    for entry in original_status.split(b"\0"):
        if not entry:
            continue
        relative = Path(os.fsdecode(entry[3:]))
        if (entry[:2] in {b"??", b"!!"} and not entry.endswith(b"/")
                and relative.parts and not relative.is_absolute() and ".." not in relative.parts):
            if _disposable(path, repo, relative):
                disposable.append(relative)
                continue
        blockers.append(_display(entry[3:]))
    # Git status does not report empty subdirectories or some special files.
    sandbox_dir = path / ".claude/.cc-writes"
    if not blockers:
        try:
            if not _empty_directory(sandbox_dir):
                blockers.append(".claude/.cc-writes")
        except (FileNotFoundError, NotADirectoryError):
            pass
    if blockers:
        raise ValueError(f"Worktree has tracked, untracked or ignored changes ({len(blockers)} blocking paths): "
                         f"{blockers[:10]}; preserve/integrate artifacts first")
    head = git(path, "rev-parse", "HEAD")
    if discard:
        unmerged = int(git(row["repo"], "rev-list", "--count", f"HEAD..{head}"))
    elif head != row["base"]:
        result = subprocess.run(["git", "-C", row["repo"], "merge-base", "--is-ancestor", head, "HEAD"],
                                capture_output=True, timeout=10)
        if result.returncode:
            raise ValueError("Worktree commits are not integrated into the source checkout")
    if disposable and _status(path) != original_status:
        raise ValueError("Worktree status changed during cleanup; inspect remaining changes before retrying")
    regenerable = 0
    copies = []
    for relative in disposable:
        # Classify again immediately before unlinking in case another writer changed a file.
        kind = _disposable(path, repo, relative, remove=True)
        if kind == "regenerable":
            regenerable += 1
        elif kind == "integrated_copy":
            copies.append(_display(relative))
        else:
            raise ValueError(f"Disposable entry changed or could not be removed: {_display(relative)!r}; workspace retained")
    if _status(path):
        raise ValueError("Worktree status changed during cleanup; inspect remaining changes before retrying")
    git(row["repo"], "worktree", "remove", str(path))  # deliberately no --force
    store.execute("UPDATE workspaces SET state='CLEANED' WHERE id=?", (row["id"],))
    # Keep the branch as a small recovery pointer. No pruning or chat deletion.
    result = {"workspace": row["id"], "state": "CLEANED", "branch_retained": row["branch"],
              "removed_regenerable": regenerable, "removed_integrated_copies": {"count": len(copies), "paths": copies[:5]}}
    if discard:
        result["unmerged_commits"] = unmerged
    return result


def _empty_directory(path, link=None):
    with _directory_fd(path) as fd, os.scandir(fd) as entries:
        return (link is None or os.path.samestat(os.fstat(fd), link.stat())) and next(entries, None) is None


def _offending_path(link, path):
    try:
        target_text = os.readlink(link)
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return None
    target = Path(target_text)
    if not target.is_relative_to(path):
        return None
    if link.parent.name != "fd":
        return target
    deleted_suffix = " (deleted)"
    directory = Path(target_text.removesuffix(deleted_suffix))
    if directory.parts[-2:] != (".claude", ".cc-writes") or not directory.is_relative_to(path):
        return target
    try:
        if target_text.endswith(deleted_suffix):
            # Check the open object since the suffix can also be part of a real name.
            opened = os.stat(link)
            if stat.S_ISDIR(opened.st_mode) and opened.st_nlink == 0:
                return None
        elif _empty_directory(target, link):
            return None
    except OSError:
        pass  # Treat an unverified bookkeeping directory as busy.
    return target


def users_of(path):
    """A completion event does not imply background shells have exited."""
    path = path.resolve()
    if Path("/proc").is_dir():
        busy = []
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                if process.stat().st_uid != os.getuid():
                    continue
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            target = _offending_path(process / "cwd", path)
            if target is None:
                try:
                    for link in (process / "fd").iterdir():
                        target = _offending_path(link, path)
                        if target is not None:
                            break
                except (FileNotFoundError, PermissionError, ProcessLookupError):
                    continue  # Native checks cover registered jobs. This scan catches visible descendants.
            if target is not None:
                try:
                    name = (process / "comm").read_text(errors="replace").rstrip("\n")
                except OSError:
                    name = "unknown"
                busy.append({"pid": process.name, "name": name, "path": _display(target)})
        return busy
    lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if Path("/usr/sbin/lsof").exists() else None)
    if not lsof:
        raise ValueError("Open-file verification unavailable; workspace retained")
    # The old terse (-t) invocation suppressed lsof warnings by default.
    result = subprocess.run([lsof, "-w", "-Fpcn0", "+D", str(path)], text=True, errors="backslashreplace",
                            capture_output=True, timeout=20)
    if result.returncode not in {0, 1} or result.stderr.strip():
        raise ValueError("Open-file verification failed; workspace retained")
    busy = {}
    for field in result.stdout.split("\0"):
        field = field.lstrip("\n")
        if field.startswith("p"):
            pid, name = field[1:], "unknown"
        elif field.startswith("c"):
            name = field[1:]
        elif field.startswith("n"):
            busy.setdefault(pid, {"pid": pid, "name": name, "path": field[1:]})
    return list(busy.values())
