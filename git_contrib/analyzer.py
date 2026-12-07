"""Analyze working tree changes and group unrelated changes into logical commits."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Sequence

from .git_ops import (
    StatusEntry,
    get_diff_numstat,
    get_diff_text,
    get_status_entries,
)


@dataclass(frozen=True)
class FileChange:
    """Detailed representation of a changed file in the working tree."""

    path: str
    state: str  # "staged", "unstaged", "untracked", "mixed"
    change_kind: str  # "added", "modified", "deleted", "renamed", "untracked"
    category: str  # Conventional Commit type candidate: feat, fix, docs, test, ci, build, chore, refactor
    scope: str
    added_lines: int = 0
    deleted_lines: int = 0
    orig_path: str | None = None


@dataclass
class CommitGroup:
    """A cohesive set of unrelated-isolated changes proposed for one commit."""

    group_id: int
    commit_type: str
    scope: str
    files: list[FileChange] = field(default_factory=list)
    rationale: str = ""

    @property
    def paths(self) -> list[str]:
        return [f.path for f in self.files]

    @property
    def total_added(self) -> int:
        return sum(f.added_lines for f in self.files)

    @property
    def total_deleted(self) -> int:
        return sum(f.deleted_lines for f in self.files)


@dataclass
class AnalysisReport:
    """Full working tree analysis with grouped commit proposals."""

    changes: list[FileChange]
    groups: list[CommitGroup]

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)


_DOC_EXTS = {".md", ".rst", ".txt", ".adoc"}
_DOC_NAMES = {"readme", "changelog", "license", "contributing", "authors", "notes"}
_BUILD_NAMES = {
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "cargo.toml",
    "go.mod",
    "makefile",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
}
_CHORE_NAMES = {".gitignore", ".gitattributes", ".editorconfig", ".env.example", ".git-contrib-ignore"}


def _classify_path(path_str: str, change_kind: str, diff_text: str = "") -> tuple[str, str]:
    """Infer Conventional Commit type and scope from path and diff."""
    p = PurePosixPath(path_str.replace("\\", "/"))
    parts = [part.lower() for part in p.parts]
    name_lower = p.name.lower()
    stem_lower = p.stem.lower()
    ext_lower = p.suffix.lower()

    # CI/CD workflows
    if ".github" in parts or ".gitlab-ci" in name_lower or "workflows" in parts:
        return "ci", "ci"

    # Tests
    if (
        "tests" in parts
        or "test" in parts
        or "__tests__" in parts
        or name_lower.startswith("test_")
        or name_lower.endswith("_test.py")
        or ".test." in name_lower
        or ".spec." in name_lower
    ):
        scope = _infer_scope(p, default="tests")
        return "test", scope

    # Documentation
    if "docs" in parts or ext_lower in _DOC_EXTS or stem_lower in _DOC_NAMES:
        scope = "docs" if len(parts) <= 1 else _infer_scope(p, default="docs")
        return "docs", scope

    # Build / packaging
    if name_lower in _BUILD_NAMES:
        return "build", "deps" if "requirements" in name_lower or "lock" in name_lower else "build"

    # Chore / repo config
    if name_lower in _CHORE_NAMES or name_lower.startswith("."):
        return "chore", "config"

    # Inspect diff content for fix/refactor signals
    diff_lower = diff_text.lower()
    if any(tok in diff_lower for tok in ("fix ", "bug", "error", "exception", "crash", "fallback", "guard")):
        return "fix", _infer_scope(p)
    if any(tok in diff_lower for tok in ("refactor", "cleanup", "simplify", "rename")):
        return "refactor", _infer_scope(p)

    # Default based on change kind
    if change_kind in ("added", "untracked"):
        return "feat", _infer_scope(p)
    return "feat" if change_kind == "modified" else "chore", _infer_scope(p)


def _infer_scope(p: PurePosixPath, default: str = "core") -> str:
    """Infer a concise scope name from the file path."""
    parts = [part for part in p.parts if part not in (".", "")]
    if len(parts) >= 2:
        top = parts[0].lower()
        if top in ("src", "lib", "app", "packages") and len(parts) >= 3:
            return _sanitize_scope(parts[1])
        if top in ("tests", "test", "docs") and len(parts) >= 2:
            stem = PurePosixPath(parts[-1]).stem.lower()
            if stem.startswith("test_"):
                stem = stem[5:]
            return _sanitize_scope(stem) or top
        return _sanitize_scope(parts[0])
    if len(parts) == 1:
        stem = PurePosixPath(parts[0]).stem.lower()
        return _sanitize_scope(stem) or default
    return default


def _sanitize_scope(raw: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in raw.lower())
    return cleaned.strip("-_") or "core"


def _entry_state_and_kind(entry: StatusEntry) -> tuple[str, str]:
    if entry.is_untracked:
        return "untracked", "untracked"
    if entry.is_staged and entry.is_unstaged:
        state = "mixed"
    elif entry.is_staged:
        state = "staged"
    else:
        state = "unstaged"

    code = entry.index_status if entry.is_staged else entry.worktree_status
    kind_map = {
        "A": "added",
        "M": "modified",
        "D": "deleted",
        "R": "renamed",
        "C": "added",
    }
    return state, kind_map.get(code, "modified")


def analyze_working_tree(repo_root) -> AnalysisReport:
    """Inspect staged, unstaged, and untracked files and cluster into commit groups."""
    entries = get_status_entries(repo_root)
    if not entries:
        return AnalysisReport(changes=[], groups=[])

    staged_stats = get_diff_numstat(repo_root, staged=True)
    unstaged_stats = get_diff_numstat(repo_root, staged=False)

    changes: list[FileChange] = []
    for entry in entries:
        state, kind = _entry_state_and_kind(entry)
        diff_text = ""
        if state in ("staged", "mixed"):
            diff_text = get_diff_text(repo_root, entry.path, staged=True)
        if state in ("unstaged", "mixed") and not diff_text:
            diff_text = get_diff_text(repo_root, entry.path, staged=False)

        category, scope = _classify_path(entry.path, kind, diff_text)
        s_add, s_del = staged_stats.get(entry.path, (0, 0))
        u_add, u_del = unstaged_stats.get(entry.path, (0, 0))
        changes.append(
            FileChange(
                path=entry.path,
                state=state,
                change_kind=kind,
                category=category,
                scope=scope,
                added_lines=s_add + u_add,
                deleted_lines=s_del + u_del,
                orig_path=entry.orig_path,
            )
        )

    groups = group_changes(changes)
    return AnalysisReport(changes=changes, groups=groups)


def group_changes(changes: Sequence[FileChange]) -> list[CommitGroup]:
    """Group changes into separate commits by (category, scope) so unrelated work stays isolated."""
    buckets: dict[tuple[str, str], list[FileChange]] = defaultdict(list)
    for ch in changes:
        buckets[(ch.category, ch.scope)].append(ch)

    # Deterministic ordering: build/chore -> feat/fix/refactor -> test -> docs -> ci
    priority = {
        "build": 0,
        "chore": 1,
        "feat": 2,
        "fix": 3,
        "refactor": 4,
        "test": 5,
        "docs": 6,
        "ci": 7,
    }
    ordered_keys = sorted(buckets.keys(), key=lambda k: (priority.get(k[0], 99), k[1]))

    groups: list[CommitGroup] = []
    for idx, (cat, scope) in enumerate(ordered_keys, start=1):
        files = sorted(buckets[(cat, scope)], key=lambda f: f.path)
        rationale = f"Isolated {cat} changes for scope '{scope}' ({len(files)} file(s))."
        groups.append(
            CommitGroup(
                group_id=idx,
                commit_type=cat,
                scope=scope,
                files=files,
                rationale=rationale,
            )
        )
    return groups

