"""Isolated synthetic Git history simulator for demonstration and testing.

SAFETY INVARIANTS:
- Operates ONLY in an isolated demonstration repository marked with
  `.git-contrib-sim-marker.json`.
- Refuses to run inside any existing non-simulation Git repository or any
  repository with configured remotes.
- Clearly labels all generated files and commit bodies as synthetic.
"""

from __future__ import annotations

import csv
import json
import random
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional, Sequence

from .git_ops import GitError, get_commit_history, run_git

SIM_MARKER_FILENAME = ".git-contrib-sim-marker.json"
_TZ_RE = re.compile(r"^[+-](?:[01]\d|2[0-3]):[0-5]\d$")


class SimulationError(RuntimeError):
    """Raised when simulation parameters or safety guards fail."""


@dataclass(frozen=True)
class PlannedCommit:
    """A single scheduled synthetic commit."""

    index: int
    author_date: str
    committer_date: str
    author_name: str
    author_email: str
    subject: str
    body: str
    target_file: str
    content: str


@dataclass
class SimulationResult:
    """Result and verification summary of a synthetic history simulation."""

    sim_repo: Path
    start_date: str
    end_date: str
    timezone: str
    distribution: str
    planned_count: int
    actual_count: int
    verified: bool
    verification_notes: list[str] = field(default_factory=list)
    daily_counts: dict[str, int] = field(default_factory=dict)
    commits: list[dict[str, str]] = field(default_factory=list)


def validate_date_range(start_str: str, end_str: str) -> tuple[date, date]:
    """Parse and validate ISO YYYY-MM-DD start and end dates (including leap years)."""
    try:
        start = date.fromisoformat(start_str.strip())
    except ValueError as exc:
        raise SimulationError(f"Invalid start date '{start_str}': expected valid YYYY-MM-DD.") from exc
    try:
        end = date.fromisoformat(end_str.strip())
    except ValueError as exc:
        raise SimulationError(f"Invalid end date '{end_str}': expected valid YYYY-MM-DD.") from exc
    if end < start:
        raise SimulationError(f"End date '{end_str}' must not precede start date '{start_str}'.")
    return start, end


def validate_timezone(tz: str) -> str:
    """Validate ±HH:MM timezone offset."""
    cleaned = tz.strip()
    if cleaned == "Z":
        return "+00:00"
    if not _TZ_RE.fullmatch(cleaned):
        raise SimulationError(f"Invalid timezone offset '{tz}'. Expected ±HH:MM (e.g. +05:30, -08:00, +00:00).")
    return cleaned


def _ensure_isolated_sim_repo(output_dir: Path) -> Path:
    """Verify `output_dir` is safe and isolated from any genuine repository."""
    target = output_dir.resolve()

    # Check if target or any ancestor is already a Git repo without our marker
    probe = target
    while True:
        git_dir = probe / ".git"
        if git_dir.exists():
            marker = probe / SIM_MARKER_FILENAME
            if not marker.is_file():
                raise SimulationError(
                    f"Refusing to run inside genuine Git repository '{probe}' "
                    f"(missing {SIM_MARKER_FILENAME}). Choose an isolated directory."
                )
            # Also refuse if any remote is configured
            r_proc = run_git(probe, ["remote"], check=False)
            if r_proc.returncode == 0 and r_proc.stdout.strip():
                raise SimulationError(
                    f"Refusing to run in '{probe}': simulation repositories must not have remotes configured."
                )
            break
        if probe.parent == probe:
            break
        probe = probe.parent

    if target.exists() and any(target.iterdir()):
        marker = target / SIM_MARKER_FILENAME
        if not marker.is_file():
            raise SimulationError(
                f"Target directory '{target}' is not empty and lacks {SIM_MARKER_FILENAME}. "
                "Provide a new or empty directory."
            )

    target.mkdir(parents=True, exist_ok=True)
    if not (target / ".git").exists():
        run_git(target, ["init"])

    marker_path = target / SIM_MARKER_FILENAME
    if not marker_path.exists():
        marker_data = {
            "synthetic": True,
            "created_by": "git-contrib simulate",
            "warning": "Demonstration repository containing synthetic timestamps only.",
        }
        marker_path.write_text(json.dumps(marker_data, indent=2) + "\n", encoding="utf-8")

    return target


def _distribute_dates(
    start: date,
    end: date,
    total_commits: int,
    distribution: str,
    rng: random.Random,
) -> list[date]:
    """Allocate `total_commits` across [start, end] according to `distribution`."""
    if total_commits <= 0:
        raise SimulationError("Commit count must be at least 1.")

    all_days: list[date] = []
    cur = start
    while cur <= end:
        all_days.append(cur)
        cur += timedelta(days=1)

    if distribution == "uniform":
        return [all_days[(i * len(all_days)) // total_commits] for i in range(total_commits)]

    if distribution == "weekdays":
        weekdays = [d for d in all_days if d.weekday() < 5]
        pool = weekdays if weekdays else all_days
        return sorted(rng.choices(pool, k=total_commits))

    if distribution == "bursty":
        # Pick ~25% of days as burst days with 5x weight
        burst_count = max(1, len(all_days) // 4)
        burst_days = set(rng.sample(all_days, k=min(burst_count, len(all_days))))
        weights = [5.0 if d in burst_days else 1.0 for d in all_days]
        return sorted(rng.choices(all_days, weights=weights, k=total_commits))

    if distribution == "random":
        return sorted(rng.choices(all_days, k=total_commits))

    raise SimulationError(
        f"Unknown distribution '{distribution}'. Choose from: uniform, weekdays, bursty, random."
    )


def plan_synthetic_commits(
    *,
    start_date: str,
    end_date: str,
    total_commits: int,
    distribution: str = "uniform",
    timezone: str = "+00:00",
    author_name: str = "Git Time Machine Demo",
    author_email: str = "demo@synthetic.local",
    message_pattern: str = "{type}({scope}): {action} {target} [synthetic]",
    seed: int = 42,
    allow_duplicate_timestamps: bool = False,
    committer_offset_seconds: int = 0,
) -> list[PlannedCommit]:
    """Build a deterministic, verifiable schedule of synthetic commits."""
    start, end = validate_date_range(start_date, end_date)
    tz = validate_timezone(timezone)
    rng = random.Random(seed)

    chosen_days = _distribute_dates(start, end, total_commits, distribution, rng)

    types = ("feat", "fix", "docs", "refactor", "test", "chore")
    scopes = ("core", "cli", "metrics", "notes", "pipeline", "config")
    actions = ("add", "update", "refine", "document", "verify", "adjust")
    targets = ("sim_module.py", "sim_notes.md", "sim_metrics.json", "sim_config.toml")

    day_seq: Counter[date] = Counter()
    planned: list[PlannedCommit] = []

    for idx, d in enumerate(chosen_days, start=1):
        occ = day_seq[d]
        day_seq[d] += 1

        if allow_duplicate_timestamps:
            dt_base = datetime(d.year, d.month, d.day, 10, 0, 0)
        else:
            # Spread within the day deterministically (09:00 + 17 min increments, wrapping safely)
            minutes_offset = (occ * 17) % (12 * 60)
            dt_base = datetime(d.year, d.month, d.day, 9, 0, 0) + timedelta(minutes=minutes_offset)

        author_iso = f"{dt_base.strftime('%Y-%m-%dT%H:%M:%S')}{tz}"
        committer_dt = dt_base + timedelta(seconds=committer_offset_seconds)
        committer_iso = f"{committer_dt.strftime('%Y-%m-%dT%H:%M:%S')}{tz}"

        c_type = types[(idx - 1) % len(types)]
        c_scope = scopes[(idx - 1) % len(scopes)]
        c_action = actions[(idx - 1) % len(actions)]
        c_target = targets[(idx - 1) % len(targets)]

        subject = message_pattern.format(
            type=c_type,
            scope=c_scope,
            action=c_action,
            target=c_target,
            index=idx,
        )
        body = (
            f"[SYNTHETIC SIMULATION #{idx}]\n"
            f"Generated for demonstration only on {d.isoformat()} ({tz}).\n"
            "Do not use to represent genuine repository activity."
        )
        rel_file = f"sim_data/{c_target}"
        content = (
            f"# [SYNTHETIC SIMULATION] {c_target}\n"
            f"# Commit #{idx} | AuthorDate: {author_iso} | CommitterDate: {committer_iso}\n"
            f"ENTRY_{idx} = '{c_type}:{c_scope}:{c_action}'\n"
        )
        planned.append(
            PlannedCommit(
                index=idx,
                author_date=author_iso,
                committer_date=committer_iso,
                author_name=author_name,
                author_email=author_email,
                subject=subject,
                body=body,
                target_file=rel_file,
                content=content,
            )
        )

    return planned


def run_simulation(
    *,
    output_dir: Path,
    start_date: str,
    end_date: str,
    total_commits: int,
    distribution: str = "uniform",
    timezone: str = "+00:00",
    author_name: str = "Git Time Machine Demo",
    author_email: str = "demo@synthetic.local",
    message_pattern: str = "{type}({scope}): {action} {target} [synthetic]",
    seed: int = 42,
    allow_duplicate_timestamps: bool = False,
    committer_offset_seconds: int = 0,
) -> SimulationResult:
    """Create/populate an isolated simulation repo and verify its integrity."""
    sim_repo = _ensure_isolated_sim_repo(output_dir)
    planned = plan_synthetic_commits(
        start_date=start_date,
        end_date=end_date,
        total_commits=total_commits,
        distribution=distribution,
        timezone=timezone,
        author_name=author_name,
        author_email=author_email,
        message_pattern=message_pattern,
        seed=seed,
        allow_duplicate_timestamps=allow_duplicate_timestamps,
        committer_offset_seconds=committer_offset_seconds,
    )

    # Configure local-only author identity inside the isolated simulation repo
    run_git(sim_repo, ["config", "user.name", author_name])
    run_git(sim_repo, ["config", "user.email", author_email])

    # Stage marker file on first commit if not yet committed
    marker_rel = SIM_MARKER_FILENAME
    for idx, item in enumerate(planned):
        file_path = sim_repo / item.target_file
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with file_path.open("a", encoding="utf-8") as fh:
            fh.write(item.content)

        to_stage = [item.target_file]
        if idx == 0:
            to_stage.append(marker_rel)
        run_git(sim_repo, ["add", "--", *to_stage])

        full_msg = f"{item.subject}\n\n{item.body}"
        run_git(
            sim_repo,
            ["commit", "-m", full_msg],
            env_overrides={
                "GIT_AUTHOR_DATE": item.author_date,
                "GIT_COMMITTER_DATE": item.committer_date,
                "GIT_AUTHOR_NAME": item.author_name,
                "GIT_AUTHOR_EMAIL": item.author_email,
                "GIT_COMMITTER_NAME": item.author_name,
                "GIT_COMMITTER_EMAIL": item.author_email,
            },
        )

    return verify_simulation(
        sim_repo=sim_repo,
        planned=planned,
        start_date=start_date,
        end_date=end_date,
        timezone=timezone,
        distribution=distribution,
    )


def verify_simulation(
    *,
    sim_repo: Path,
    planned: Sequence[PlannedCommit],
    start_date: str,
    end_date: str,
    timezone: str,
    distribution: str,
) -> SimulationResult:
    """Verify commit dates, author identities, counts, and Git object integrity."""
    notes: list[str] = []
    verified = True

    history = get_commit_history(sim_repo, limit=max(len(planned) + 50, 100), include_files=True)
    # History is newest-first; reverse to match chronological planned order
    chronological = list(reversed(history))

    if len(chronological) < len(planned):
        verified = False
        notes.append(f"Commit count mismatch: expected at least {len(planned)}, found {len(chronological)}.")

    # Compare tail of chronological commits (in case sim_repo had prior simulation runs)
    recent_slice = chronological[-len(planned):] if len(chronological) >= len(planned) else chronological
    for exp, actual in zip(planned, recent_slice):
        if actual.author_date != exp.author_date:
            verified = False
            notes.append(f"Commit #{exp.index} author_date mismatch: {actual.author_date} != {exp.author_date}")
        if actual.committer_date != exp.committer_date:
            verified = False
            notes.append(f"Commit #{exp.index} committer_date mismatch: {actual.committer_date} != {exp.committer_date}")
        if actual.author_name != exp.author_name or actual.author_email != exp.author_email:
            verified = False
            notes.append(f"Commit #{exp.index} author mismatch: {actual.author_name} <{actual.author_email}>")
        if actual.subject != exp.subject:
            verified = False
            notes.append(f"Commit #{exp.index} subject mismatch: {actual.subject}")

    fsck_proc = run_git(sim_repo, ["fsck", "--full"], check=False)
    if fsck_proc.returncode != 0:
        verified = False
        notes.append(f"git fsck failed: {fsck_proc.stderr.strip()}")

    if not (sim_repo / SIM_MARKER_FILENAME).is_file():
        verified = False
        notes.append(f"Missing simulation marker {SIM_MARKER_FILENAME}.")

    daily_counts: dict[str, int] = {}
    commit_rows: list[dict[str, str]] = []
    for c in chronological:
        day = c.author_date[:10]
        daily_counts[day] = daily_counts.get(day, 0) + 1
        commit_rows.append({
            "sha": c.short_sha,
            "author_date": c.author_date,
            "committer_date": c.committer_date,
            "author_name": c.author_name,
            "author_email": c.author_email,
            "subject": c.subject,
            "files": ";".join(c.files),
        })

    if verified:
        notes.append(
            f"Verified {len(recent_slice)} simulated commit(s), timestamps ({timezone}), "
            "author identities, and git fsck integrity."
        )

    return SimulationResult(
        sim_repo=sim_repo,
        start_date=start_date,
        end_date=end_date,
        timezone=timezone,
        distribution=distribution,
        planned_count=len(planned),
        actual_count=len(chronological),
        verified=verified,
        verification_notes=notes,
        daily_counts=dict(sorted(daily_counts.items())),
        commits=commit_rows,
    )


def render_calendar_heatmap(daily_counts: dict[str, int], start_str: str, end_str: str) -> str:
    """Render an ASCII/Unicode calendar heatmap for [start_str, end_str]."""
    start = date.fromisoformat(start_str)
    end = date.fromisoformat(end_str)
    max_c = max(daily_counts.values(), default=0)

    def _glyph(count: int) -> str:
        if count <= 0:
            return "·"
        if max_c <= 1:
            return "█"
        ratio = count / max_c
        if ratio <= 0.25:
            return "░"
        if ratio <= 0.50:
            return "▒"
        if ratio <= 0.75:
            return "▓"
        return "█"

    lines = [
        f"Calendar Heatmap ({start_str} to {end_str})  [Legend: · 0  ░ low  ▒ med  ▓ high  █ max]",
        "Mon Tue Wed Thu Fri Sat Sun",
    ]

    # Align to Monday of the start week
    cur = start - timedelta(days=start.weekday())
    while cur <= end:
        row_cells: list[str] = []
        for _ in range(7):
            if start <= cur <= end:
                cnt = daily_counts.get(cur.isoformat(), 0)
                row_cells.append(f" {_glyph(cnt)} ")
            else:
                row_cells.append("   ")
            cur += timedelta(days=1)
        week_label = (cur - timedelta(days=7)).isoformat()
        lines.append(" ".join(row_cells) + f"  ({week_label})")

    return "\n".join(lines)


def export_simulation_json(result: SimulationResult, out_path: Path) -> Path:
    """Export simulation metadata, daily counts, and commits to JSON."""
    payload = {
        "sim_repo": str(result.sim_repo),
        "start_date": result.start_date,
        "end_date": result.end_date,
        "timezone": result.timezone,
        "distribution": result.distribution,
        "planned_count": result.planned_count,
        "actual_count": result.actual_count,
        "verified": result.verified,
        "verification_notes": result.verification_notes,
        "daily_counts": result.daily_counts,
        "commits": result.commits,
    }
    resolved = out_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return resolved


def export_simulation_csv(result: SimulationResult, out_path: Path) -> Path:
    """Export simulated commits to CSV."""
    resolved = out_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["sha", "author_date", "committer_date", "author_name", "author_email", "subject", "files"]
    with resolved.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in result.commits:
            writer.writerow(row)
    return resolved
