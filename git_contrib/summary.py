"""Daily contribution summaries, chronological timelines, and full reports."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .activity_log import ActivityEntry, load_activities
from .commit_msg import evaluate_commit_quality
from .git_ops import CommitRecord, get_commit_history, inspect_repo
from .scanner import scan_paths


@dataclass
class DayContribution:
    """Aggregated actual work completed on a single calendar day."""

    day: str  # YYYY-MM-DD
    commits: list[CommitRecord] = field(default_factory=list)
    activities: list[ActivityEntry] = field(default_factory=list)


def build_daily_contributions(
    repo_root: Path,
    *,
    since: Optional[str] = None,
    until: Optional[str] = None,
    commit_limit: int = 200,
) -> list[DayContribution]:
    """Aggregate actual Git commits and activity log entries by calendar day."""
    commits = get_commit_history(repo_root, limit=commit_limit, since=since, until=until, include_files=True)
    activities = load_activities(repo_root)

    by_day: dict[str, DayContribution] = {}

    for c in commits:
        day = c.author_date[:10]
        if since and day < since[:10]:
            continue
        if until and day > until[:10]:
            continue
        if day not in by_day:
            by_day[day] = DayContribution(day=day)
        by_day[day].commits.append(c)

    for act in activities:
        day = act.work_date[:10]
        if since and day < since[:10]:
            continue
        if until and day > until[:10]:
            continue
        if day not in by_day:
            by_day[day] = DayContribution(day=day)
        by_day[day].activities.append(act)

    return [by_day[d] for d in sorted(by_day.keys(), reverse=True)]


def format_daily_summary(days: list[DayContribution]) -> str:
    """Format daily contributions as a readable text summary."""
    if not days:
        return "No recorded commits or activity log entries found for the specified range."

    lines: list[str] = ["Daily Contribution Summary", "=" * 26]
    total_commits = 0
    total_activities = 0
    for d in days:
        total_commits += len(d.commits)
        total_activities += len(d.activities)
        lines.append(f"\n{d.day}  ({len(d.commits)} commit(s), {len(d.activities)} log entry/entries)")
        for c in d.commits:
            lines.append(f"  [commit {c.short_sha}] {c.subject}")
        for a in d.activities:
            sha_tag = f" -> {a.commit_sha}" if a.commit_sha else ""
            lines.append(f"  [{a.source}{sha_tag}] {a.summary}")
    lines.append(f"\nTotal: {len(days)} active day(s), {total_commits} commit(s), {total_activities} activity entry/entries.")
    return "\n".join(lines)


def format_timeline(days: list[DayContribution]) -> str:
    """Format a chronological timeline (oldest to newest) of work."""
    if not days:
        return "Timeline is empty (no commits or activity entries found)."

    lines: list[str] = ["Development Timeline (chronological)", "=" * 36]
    for d in sorted(days, key=lambda x: x.day):
        lines.append(f"\n* {d.day}")
        for c in reversed(d.commits):
            time_part = c.author_date[11:19] if len(c.author_date) >= 19 else ""
            lines.append(f"  {time_part}  [commit {c.short_sha}] {c.subject} ({len(c.files)} file(s))")
        for a in d.activities:
            ev = f" | evidence: {', '.join(a.evidence)}" if a.evidence else ""
            lines.append(f"  [log:{a.source}] {a.summary}{ev}")
    return "\n".join(lines)


def generate_markdown_report(
    repo_root: Path,
    *,
    since: Optional[str] = None,
    until: Optional[str] = None,
    history_limit: int = 50,
) -> str:
    """Generate a comprehensive Markdown report of repo state, quality, scan, and daily work."""
    inspection = inspect_repo(repo_root, history_limit=history_limit)
    scan_report = scan_paths(repo_root)
    commits = get_commit_history(repo_root, limit=history_limit, since=since, until=until)
    quality_results = [evaluate_commit_quality(c) for c in commits]
    days = build_daily_contributions(repo_root, since=since, until=until, commit_limit=history_limit)

    avg_score = (
        round(sum(q.score for q in quality_results) / len(quality_results), 1)
        if quality_results
        else 0.0
    )
    conv_count = sum(1 for q in quality_results if q.is_conventional)

    lines: list[str] = [
        f"# Contribution & Hygiene Report: `{repo_root.name}`",
        "",
        "## Repository Overview",
        f"- **Path**: `{repo_root}`",
        f"- **Current Branch**: `{inspection.current_branch}`",
        f"- **HEAD**: `{inspection.head_sha or '(none)'}`",
        f"- **Local Branches**: {len(inspection.local_branches)}",
        f"- **Remotes**: {', '.join(inspection.remotes.keys()) if inspection.remotes else '(none)'}",
        f"- **Working Tree**: {inspection.staged_count} staged, {inspection.unstaged_count} unstaged, {inspection.untracked_count} untracked",
        "",
        "## Security & Hygiene Scan",
        f"- **Findings**: {len(scan_report.findings)} (suppressed: {scan_report.suppressed_count})",
    ]
    for f in scan_report.findings:
        lines.append(f"  - {scan_report.format_finding(f)}")

    lines.extend([
        "",
        "## Commit Quality",
        f"- **Evaluated Commits**: {len(quality_results)}",
        f"- **Conventional Commits**: {conv_count}/{len(quality_results)}",
        f"- **Average Quality Score**: {avg_score}/100",
        "",
        "## Daily Contributions",
    ])
    if not days:
        lines.append("- No commits or activity entries found in the selected range.")
    else:
        for d in days:
            lines.append(f"### {d.day}")
            for c in d.commits:
                lines.append(f"- `{c.short_sha}` {c.subject}")
            for a in d.activities:
                lines.append(f"- *[{a.source}]* {a.summary}")
    return "\n".join(lines)

