"""Safe, non-destructive Git operations targeting an explicit repository."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Sequence


class GitError(RuntimeError):
    """Raised when a Git command fails or target is not a valid repository."""


@dataclass(frozen=True)
class StatusEntry:
    """Represents a single entry from `git status --porcelain=v1 -z`."""

    index_status: str
    worktree_status: str
    path: str
    orig_path: Optional[str] = None

    @property
    def is_untracked(self) -> bool:
        return self.index_status == "?" and self.worktree_status == "?"

    @property
    def is_staged(self) -> bool:
        return self.index_status not in (" ", "?", "!")

    @property
    def is_unstaged(self) -> bool:
        return self.worktree_status not in (" ", "?", "!")


@dataclass(frozen=True)
class CommitRecord:
    """Represents a Git commit from history."""

    sha: str
    short_sha: str
    author_name: str
    author_email: str
    author_date: str
    committer_date: str
    subject: str
    body: str = ""
    files: tuple[str, ...] = ()


@dataclass
class RepoInspection:
    """Summary of a repository's current state."""

    repo_root: Path
    current_branch: str
    head_sha: Optional[str]
    is_empty: bool
    local_branches: list[str] = field(default_factory=list)
    remote_branches: list[str] = field(default_factory=list)
    remotes: dict[str, str] = field(default_factory=dict)
    recent_commits: list[CommitRecord] = field(default_factory=list)
    staged_count: int = 0
    unstaged_count: int = 0
    untracked_count: int = 0


_FORBIDDEN_SUBCOMMANDS = frozenset({"filter-branch"})


def run_git(
    repo_path: Path,
    args: Sequence[str],
    *,
    env_overrides: Optional[Mapping[str, str]] = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a non-destructive Git command in `repo_path`."""
    if not args:
        raise ValueError("Git arguments must not be empty.")
    if args[0] in _FORBIDDEN_SUBCOMMANDS:
        raise GitError(f"Refusing to run destructive Git command: {args[0]}")

    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    if env_overrides:
        env.update(env_overrides)

    cmd = ["git", "-C", str(repo_path), *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if check and proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return proc


def resolve_repo_root(target: Optional[Path | str] = None) -> Path:
    """Resolve the top-level Git repository root for `target` (defaults to CWD)."""
    base = Path(target).resolve() if target is not None else Path.cwd().resolve()
    if base.is_file():
        base = base.parent
    if not base.exists():
        raise GitError(f"Target path does not exist: {base}")

    proc = run_git(base, ["rev-parse", "--show-toplevel"], check=False)
    if proc.returncode != 0:
        raise GitError(f"Not a Git repository: {base}")
    return Path(proc.stdout.strip()).resolve()


def is_repo_empty(repo_root: Path) -> bool:
    """Return True if the repository has no commits yet."""
    proc = run_git(repo_root, ["rev-parse", "--verify", "HEAD"], check=False)
    return proc.returncode != 0


def get_current_branch(repo_root: Path) -> str:
    """Return current branch name, or detached HEAD description."""
    proc = run_git(repo_root, ["symbolic-ref", "--short", "HEAD"], check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    head_proc = run_git(repo_root, ["rev-parse", "--short", "HEAD"], check=False)
    if head_proc.returncode == 0 and head_proc.stdout.strip():
        return f"HEAD detached at {head_proc.stdout.strip()}"
    return "(unborn)"


def get_status_entries(repo_root: Path) -> list[StatusEntry]:
    """Parse `git status --porcelain=v1 -z` into StatusEntry objects."""
    proc = run_git(repo_root, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    raw = proc.stdout
    if not raw:
        return []

    tokens = raw.split("\0")
    entries: list[StatusEntry] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if not token:
            idx += 1
            continue
        if len(token) < 4:
            idx += 1
            continue
        x = token[0]
        y = token[1]
        path = token[3:]
        orig_path: Optional[str] = None
        if x in ("R", "C") or y in ("R", "C"):
            if idx + 1 < len(tokens) and tokens[idx + 1]:
                orig_path = tokens[idx + 1]
                idx += 1
        entries.append(
            StatusEntry(
                index_status=x,
                worktree_status=y,
                path=path,
                orig_path=orig_path,
            )
        )
        idx += 1
    return entries


def get_diff_text(repo_root: Path, path: str, *, staged: bool = False) -> str:
    """Return unified diff for a specific path."""
    args = ["diff", "--no-color"]
    if staged:
        args.append("--cached")
    args.extend(["--", path])
    proc = run_git(repo_root, args, check=False)
    return proc.stdout if proc.returncode == 0 else ""


def get_diff_numstat(repo_root: Path, *, staged: bool = False) -> dict[str, tuple[int, int]]:
    """Return {path: (added_lines, deleted_lines)} for staged or unstaged changes."""
    args = ["diff", "--numstat"]
    if staged:
        args.append("--cached")
    proc = run_git(repo_root, args, check=False)
    stats: dict[str, tuple[int, int]] = {}
    if proc.returncode != 0:
        return stats
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        add_s, del_s, path = parts
        added = int(add_s) if add_s.isdigit() else 0
        deleted = int(del_s) if del_s.isdigit() else 0
        stats[path] = (added, deleted)
    return stats


def get_commit_history(
    repo_root: Path,
    *,
    limit: int = 50,
    since: Optional[str] = None,
    until: Optional[str] = None,
    include_files: bool = False,
) -> list[CommitRecord]:
    """Fetch commit history using unambiguous ASCII record/field separators."""
    if is_repo_empty(repo_root):
        return []

    rec_sep = "\x1e"
    fld_sep = "\x1f"
    fmt = fld_sep.join(["%H", "%h", "%an", "%ae", "%aI", "%cI", "%s", "%b"]) + rec_sep
    args = ["log", f"-n{limit}", f"--format={fmt}"]
    if since:
        args.append(f"--since={since}")
    if until:
        args.append(f"--until={until}")

    proc = run_git(repo_root, args)
    records: list[CommitRecord] = []
    for chunk in proc.stdout.split(rec_sep):
        chunk = chunk.strip("\r\n")
        if not chunk:
            continue
        # If --name-only was used, files appear after the record separator of the previous item
        # Actually with --format=...%x1e and --name-only, git prints:
        # <fields><rec_sep>\n<file1>\n<file2>\n\n<fields><rec_sep>...
        # So splitting on rec_sep puts files at the start of the NEXT chunk.
        # Handle that cleanly by fetching files separately only if needed or parsing properly.
        fields = chunk.split(fld_sep)
        if len(fields) < 8:
            continue
        sha = fields[0].strip()
        files: tuple[str, ...] = ()
        if include_files:
            f_proc = run_git(
                repo_root,
                ["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha],
                check=False,
            )
            if f_proc.returncode == 0:
                files = tuple(line.strip() for line in f_proc.stdout.splitlines() if line.strip())
        records.append(
            CommitRecord(
                sha=sha,
                short_sha=fields[1].strip(),
                author_name=fields[2].strip(),
                author_email=fields[3].strip(),
                author_date=fields[4].strip(),
                committer_date=fields[5].strip(),
                subject=fields[6].strip(),
                body=fields[7].strip(),
                files=files,
            )
        )
    return records


def inspect_repo(repo_root: Path, *, history_limit: int = 10) -> RepoInspection:
    """Inspect branches, remotes, status counts, and recent commits."""
    empty = is_repo_empty(repo_root)
    branch = get_current_branch(repo_root)
    head_sha: Optional[str] = None
    if not empty:
        head_sha = run_git(repo_root, ["rev-parse", "--short", "HEAD"]).stdout.strip()

    local_branches: list[str] = []
    b_proc = run_git(repo_root, ["for-each-ref", "--format=%(refname:short)", "refs/heads"], check=False)
    if b_proc.returncode == 0:
        local_branches = [b.strip() for b in b_proc.stdout.splitlines() if b.strip()]

    remote_branches: list[str] = []
    rb_proc = run_git(repo_root, ["for-each-ref", "--format=%(refname:short)", "refs/remotes"], check=False)
    if rb_proc.returncode == 0:
        remote_branches = [b.strip() for b in rb_proc.stdout.splitlines() if b.strip()]

    remotes: dict[str, str] = {}
    r_proc = run_git(repo_root, ["remote", "-v"], check=False)
    if r_proc.returncode == 0:
        for line in r_proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] not in remotes:
                remotes[parts[0]] = parts[1]

    entries = get_status_entries(repo_root)
    staged = sum(1 for e in entries if e.is_staged)
    unstaged = sum(1 for e in entries if e.is_unstaged)
    untracked = sum(1 for e in entries if e.is_untracked)

    recent = get_commit_history(repo_root, limit=history_limit)

    return RepoInspection(
        repo_root=repo_root,
        current_branch=branch,
        head_sha=head_sha,
        is_empty=empty,
        local_branches=local_branches,
        remote_branches=remote_branches,
        remotes=remotes,
        recent_commits=recent,
        staged_count=staged,
        unstaged_count=unstaged,
        untracked_count=untracked,
    )


def stage_files(repo_root: Path, paths: Sequence[str]) -> None:
    """Stage an explicit list of paths."""
    if not paths:
        return
    run_git(repo_root, ["add", "--", *paths])


def create_commit(
    repo_root: Path,
    message: str,
    *,
    author_date: Optional[str] = None,
) -> str:
    """Create a Git commit and return the resulting short SHA.

    `author_date` is only passed when explicitly verified by the historical
    import workflow; `GIT_COMMITTER_DATE` is never backdated so commit history
    remains honest.
    """
    if not message.strip():
        raise GitError("Commit message must not be empty.")
    env_overrides: dict[str, str] = {}
    if author_date:
        env_overrides["GIT_AUTHOR_DATE"] = author_date

    run_git(repo_root, ["commit", "-m", message], env_overrides=env_overrides or None)
    return run_git(repo_root, ["rev-parse", "--short", "HEAD"]).stdout.strip()


def push_branch(
    repo_root: Path,
    remote: str,
    branch: str,
    *,
    set_upstream: bool = False,
) -> str:
    """Push a branch to a remote without force flags."""
    args = ["push"]
    if set_upstream:
        args.append("-u")
    args.extend([remote, branch])
    proc = run_git(repo_root, args)
    return (proc.stdout + "\n" + proc.stderr).strip()
