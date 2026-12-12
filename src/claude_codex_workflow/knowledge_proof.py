"""Validate native patch evidence without persisting file contents or tool output."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

MAX_BYTES = 128 * 1024
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*")


def reverse_update(after, diff):
    """Reverse a single-file unified diff at exact offsets, without fuzzy matching."""
    current = after.decode().splitlines(keepends=True)
    patch = diff.splitlines(keepends=True)
    if len(patch) >= 2 and patch[0].startswith("--- ") and patch[1].startswith("+++ "):
        patch = patch[2:]
    original, pos, i = [], 0, 0
    if not patch:
        return None
    while i < len(patch):
        header = HUNK.fullmatch(patch[i].rstrip("\n"))
        if not header:
            return None
        old_count = int(header[2] or 1)
        new_count = int(header[4] or 1)
        old_start = int(header[1]) - bool(old_count)
        start = int(header[3]) - bool(new_count)
        if not pos <= start <= len(current) or old_start != len(original) + start - pos:
            return None
        i += 1
        old, new = [], []
        while i < len(patch) and patch[i][0] in " +-":
            line = patch[i]
            i += 1
            text = line[1:]
            if i < len(patch) and patch[i].rstrip("\n") == r"\ No newline at end of file":
                i += 1
                text = text.removesuffix("\n")
            if line[0] != "+":
                old.append(text)
            if line[0] != "-":
                new.append(text)
        if (len(old), len(new)) != (old_count, new_count) or current[start:start + new_count] != new:
            return None
        original.extend(current[pos:start])
        original.extend(old)
        pos = start + new_count
    return "".join(original + current[pos:]).encode()


def patch_hashes(root: Path, changes, indexed):
    """Return exact file transitions proven by a completed patch item."""
    result = []
    for change in changes[:40]:
        try:
            path = root / change["path"]
            resolved = path.resolve()
            if not resolved.is_relative_to(root) or path != resolved:
                continue  # Do not claim a path through a symlink or ambiguous spelling.
            rel = str(resolved.relative_to(root))
            if rel not in indexed or not path.is_file():
                continue
            kind, diff = change["kind"], change["diff"]
            if not isinstance(diff, str) or len(diff) > MAX_BYTES or kind.get("move_path"):
                continue
            with path.open("rb") as handle:
                after = handle.read(MAX_BYTES + 1)
            if len(after) > MAX_BYTES:
                continue
            after_hash = hashlib.sha256(after).hexdigest()
            if kind["type"] == "update":
                before = reverse_update(after, diff)
                if before is None or before == after:
                    continue
                before_hash = hashlib.sha256(before).hexdigest()
            elif kind["type"] == "add" and after == diff.encode():
                before_hash = None
            else:
                continue
            result.append({"path": rel, "before": before_hash, "after": after_hash})
        except (OSError, KeyError, RuntimeError, TypeError, ValueError):
            continue  # Missing or unsupported proof keeps dispatch conservative.
    return result
