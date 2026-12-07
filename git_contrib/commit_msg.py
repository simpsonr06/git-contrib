"""Conventional Commit generation, explanation, and quality auditing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Sequence

from .analyzer import CommitGroup, FileChange
from .git_ops import CommitRecord

_CONVENTIONAL_RE = re.compile(
    r"^(?P<type>feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(?:\((?P<scope>[a-zA-Z0-9_./-]+)\))?"
    r"(?P<breaking>!)?: "
    r"(?P<subject>.+)$"
)
_VAGUE_SUBJECTS = {
    "wip",
    "fix",
    "fixes",
    "update",
    "updates",
    "changes",
    "misc",
    "stuff",
    "test",
    "commit",
    "temp",
    "tmp",
    "asdf",
}


@dataclass
class CommitQualityResult:
    """Quality assessment for a single commit message."""

    sha: str
    subject: str
    score: int  # 0..100
    is_conventional: bool
    issues: list[str] = field(default_factory=list)


def generate_commit_message(group: CommitGroup) -> str:
    """Generate a Conventional Commit message with subject and structured body."""
    subject = _build_subject(group)
    header = f"{group.commit_type}({group.scope}): {subject}"
    if len(header) > 72:
        max_subj = max(16, 72 - len(f"{group.commit_type}({group.scope}): "))
        header = f"{group.commit_type}({group.scope}): {subject[:max_subj].rstrip()}"

    lines = [header, ""]
    lines.append("Changes:")
    for fc in group.files[:12]:
        stat = f"+{fc.added_lines}/-{fc.deleted_lines}" if (fc.added_lines or fc.deleted_lines) else fc.change_kind
        lines.append(f"- {fc.path} ({stat})")
    if len(group.files) > 12:
        lines.append(f"- ... and {len(group.files) - 12} more file(s)")
    return "\n".join(lines)


def _build_subject(group: CommitGroup) -> str:
    files = group.files
    if len(files) == 1:
        f = files[0]
        name = PurePosixPath(f.path).name
        verb = {
            "added": "add",
            "untracked": "add",
            "deleted": "remove",
            "renamed": "rename",
            "modified": "update",
        }.get(f.change_kind, "update")
        return f"{verb} {name}"

    kinds = {f.change_kind for f in files}
    if kinds <= {"added", "untracked"}:
        verb = "add"
    elif kinds == {"deleted"}:
        verb = "remove"
    else:
        verb = "update"

    noun = {
        "test": "test coverage",
        "docs": "documentation",
        "build": "build configuration",
        "ci": "CI workflow",
        "chore": "repository configuration",
        "fix": "error handling and behavior",
        "refactor": "module structure",
    }.get(group.commit_type, f"{group.scope} implementation")
    return f"{verb} {noun}"


def evaluate_commit_quality(commit: CommitRecord) -> CommitQualityResult:
    """Score a commit message against Conventional Commits and clarity rules."""
    subject = commit.subject.strip()
    issues: list[str] = []
    score = 100

    match = _CONVENTIONAL_RE.match(subject)
    is_conventional = match is not None
    if not is_conventional:
        issues.append("Not in Conventional Commits format: <type>(<scope>): <subject>")
        score -= 35
        desc = subject
    else:
        desc = match.group("subject").strip()

    if len(subject) > 72:
        issues.append(f"Subject exceeds 72 characters ({len(subject)})")
        score -= 15

    if desc.endswith("."):
        issues.append("Subject should not end with a trailing period")
        score -= 5

    desc_words = desc.lower().split()
    if len(desc_words) < 2 or desc.lower() in _VAGUE_SUBJECTS:
        issues.append("Subject is too vague; describe what changed and why")
        score -= 25

    if desc and desc[0].isupper() and is_conventional:
        # Conventional commits conventionally start lowercase after `: `
        issues.append("Description after ':' should start with a lowercase imperative verb")
        score -= 5

    return CommitQualityResult(
        sha=commit.short_sha,
        subject=subject,
        score=max(0, score),
        is_conventional=is_conventional,
        issues=issues,
    )


def explain_group(group: CommitGroup) -> str:
    """Produce a human-readable explanation of a proposed commit group."""
    msg = generate_commit_message(group)
    header = msg.splitlines()[0]
    parts = [
        f"Group #{group.group_id}: {header}",
        f"  Rationale : {group.rationale}",
        f"  Diff stats: +{group.total_added} / -{group.total_deleted} lines across {len(group.files)} file(s)",
        "  Files:",
    ]
    for fc in group.files:
        parts.append(f"    - [{fc.state}] {fc.path} ({fc.change_kind})")
    return "\n".join(parts)


def explain_commit(commit: CommitRecord) -> str:
    """Produce a plain-language explanation of an existing commit."""
    q = evaluate_commit_quality(commit)
    lines = [
        f"Commit {commit.short_sha} ({commit.author_date[:10]})",
        f"  Author  : {commit.author_name} <{commit.author_email}>",
        f"  Subject : {commit.subject}",
        f"  Quality : {q.score}/100 ({'Conventional' if q.is_conventional else 'Non-conventional'})",
    ]
    if q.issues:
        lines.append("  Notes   : " + "; ".join(q.issues))
    if commit.files:
        lines.append(f"  Files ({len(commit.files)}):")
        for f in commit.files[:15]:
            lines.append(f"    - {f}")
        if len(commit.files) > 15:
            lines.append(f"    - ... and {len(commit.files) - 15} more")
    if commit.body:
        lines.append("  Body:")
        for b_line in commit.body.splitlines()[:8]:
            lines.append(f"    {b_line}")
    return "\n".join(lines)

