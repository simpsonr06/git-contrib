"""CLI entry point for the Git Contribution Management Workflow."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional, Sequence

from .activity_log import (
    ActivityLogError,
    append_activity,
    prepare_historical_import,
    record_commit_activity,
)
from .analyzer import analyze_working_tree
from .commit_msg import (
    evaluate_commit_quality,
    explain_commit,
    explain_group,
    generate_commit_message,
)
from .git_ops import (
    GitError,
    create_commit,
    get_commit_history,
    get_current_branch,
    inspect_repo,
    push_branch,
    resolve_repo_root,
    stage_files,
)
from .scanner import scan_paths
from .simulator import (
    SIM_MARKER_FILENAME,
    SimulationError,
    export_simulation_csv,
    export_simulation_json,
    render_calendar_heatmap,
    run_simulation,
)
from .summary import (
    build_daily_contributions,
    format_daily_summary,
    format_timeline,
    generate_markdown_report,
)
from .tester import require_interactive_approval, run_tests


def _cmd_inspect(args: argparse.Namespace, repo_root: Path) -> int:
    info = inspect_repo(repo_root, history_limit=args.limit)
    print(f"Repository : {info.repo_root}")
    print(f"Branch     : {info.current_branch}")
    print(f"HEAD       : {info.head_sha or '(unborn / no commits)'}")
    print(f"Branches   : {', '.join(info.local_branches) if info.local_branches else '(none)'}")
    if info.remote_branches:
        print(f"Remote Br. : {', '.join(info.remote_branches)}")
    if info.remotes:
        print("Remotes    :")
        for name, url in info.remotes.items():
            print(f"  - {name}: {url}")
    else:
        print("Remotes    : (none configured)")
    print(
        f"Working    : {info.staged_count} staged, {info.unstaged_count} unstaged, {info.untracked_count} untracked"
    )
    if info.recent_commits:
        print(f"\nRecent Commits (last {len(info.recent_commits)}):")
        for c in info.recent_commits:
            print(f"  {c.short_sha}  {c.author_date[:10]}  {c.subject}")
    return 0


def _cmd_analyze(args: argparse.Namespace, repo_root: Path) -> int:
    report = analyze_working_tree(repo_root)
    if not report.has_changes:
        print("Working tree is clean. No staged, unstaged, or untracked changes.")
        return 0

    print(f"Analyzed {len(report.changes)} changed file(s) -> {len(report.groups)} commit group(s):\n")
    for grp in report.groups:
        msg = generate_commit_message(grp)
        print(f"--- Group #{grp.group_id} ({grp.commit_type}/{grp.scope}) ---")
        print(f"Rationale: {grp.rationale}")
        print("Files:")
        for fc in grp.files:
            print(f"  [{fc.state:9s}] {fc.path} (+{fc.added_lines}/-{fc.deleted_lines})")
        print("\nSuggested Commit Message:")
        print(msg)
        print()
    return 0


def _cmd_scan(args: argparse.Namespace, repo_root: Path) -> int:
    report = scan_paths(repo_root)
    if not report.findings:
        print(f"Security & hygiene scan passed (0 issues, {report.suppressed_count} suppressed).")
        return 0

    print(f"Security & hygiene scan found {len(report.findings)} issue(s) ({report.suppressed_count} suppressed):")
    for f in report.findings:
        print(f"  {report.format_finding(f)}")
    return 1 if report.has_blocking_issues else 0


def _cmd_test(args: argparse.Namespace, repo_root: Path) -> int:
    res = run_tests(repo_root, custom_command=args.test_cmd)
    print(f"Command: {res.command}")
    if res.output:
        print(res.output)
    if not res.executed:
        return 0
    print(f"Tests {'PASSED' if res.passed else 'FAILED'} (exit code {res.returncode}).")
    return 0 if res.passed else 1


def _cmd_commit(
    args: argparse.Namespace,
    repo_root: Path,
    *,
    input_fn: Optional[Callable[[str], str]] = None,
) -> int:
    analysis = analyze_working_tree(repo_root)
    if not analysis.has_changes:
        print("Nothing to commit: working tree is clean.")
        return 0

    scan = scan_paths(repo_root)
    if scan.has_blocking_issues:
        print("Commit blocked by security/hygiene scan:")
        for f in scan.findings:
            print(f"  {scan.format_finding(f)}")
        print("Resolve issues or add safe suppressions in .git-contrib-ignore before committing.")
        return 1

    if not args.skip_tests:
        test_res = run_tests(repo_root, custom_command=args.test_cmd)
        print(f"Pre-commit test check ({test_res.command}): {'PASS' if test_res.passed else 'FAIL'}")
        if test_res.executed and not test_res.passed:
            if test_res.output:
                print(test_res.output)
            print("Commit blocked because tests failed.")
            return 1

    committed = 0
    for grp in analysis.groups:
        msg = generate_commit_message(grp)
        print(f"\n=== Proposed Commit #{grp.group_id} ===")
        print(explain_group(grp))
        print("\nMessage:\n" + msg)

        if not require_interactive_approval(
            f"\nApprove staging and creating commit #{grp.group_id}?",
            input_fn=input_fn,
        ):
            print(f"Skipped commit #{grp.group_id} (explicit interactive approval not granted).")
            continue

        stage_files(repo_root, grp.paths)
        sha = create_commit(repo_root, msg)
        header = msg.splitlines()[0]
        record_commit_activity(
            repo_root,
            commit_sha=sha,
            summary=header,
            files=grp.paths,
        )
        print(f"Created commit {sha}: {header}")
        committed += 1

    print(f"\nDone. Created {committed} of {len(analysis.groups)} proposed commit(s).")
    return 0


def _cmd_push(
    args: argparse.Namespace,
    repo_root: Path,
    *,
    input_fn: Optional[Callable[[str], str]] = None,
) -> int:
    if (repo_root / SIM_MARKER_FILENAME).is_file():
        print(
            "Refusing to push a synthetic simulation repository to a remote. "
            "Synthetic history must remain isolated from personal contribution profiles."
        )
        return 1

    info = inspect_repo(repo_root, history_limit=5)
    if not info.remotes:
        print("No remotes configured in this repository. Cannot push.")
        return 1

    remote = args.remote or ("origin" if "origin" in info.remotes else next(iter(info.remotes)))
    branch = args.branch or get_current_branch(repo_root)
    if branch.startswith("HEAD detached") or branch == "(unborn)":
        print(f"Cannot push from '{branch}'. Checkout a named branch with commits first.")
        return 1

    print(f"Push Plan:")
    print(f"  Repository : {repo_root}")
    print(f"  Remote     : {remote} ({info.remotes.get(remote, 'unknown')})")
    print(f"  Branch     : {branch}")
    if info.recent_commits:
        print("  Latest Commits:")
        for c in info.recent_commits[:5]:
            print(f"    {c.short_sha}  {c.subject}")

    if not require_interactive_approval(
        f"\nApprove pushing '{branch}' to '{remote}'?",
        input_fn=input_fn,
    ):
        print("Push cancelled (explicit interactive approval not granted).")
        return 1

    out = push_branch(repo_root, remote, branch, set_upstream=args.set_upstream)
    if out:
        print(out)
    print(f"Pushed '{branch}' to '{remote}'.")
    return 0


def _cmd_import(args: argparse.Namespace, repo_root: Path) -> int:
    try:
        entry = prepare_historical_import(
            repo_root,
            work_date=args.date,
            files=args.files,
            summary=args.summary,
            evidence=args.evidence,
        )
    except ActivityLogError as exc:
        print(f"Historical import rejected: {exc}")
        return 1

    log_path = append_activity(repo_root, entry)
    print(f"Recorded verified historical import for {entry.work_date} in {log_path}.")
    print(f"  Files   : {', '.join(entry.files)}")
    print(f"  Evidence: {', '.join(entry.evidence)}")
    return 0


def _cmd_summary(args: argparse.Namespace, repo_root: Path) -> int:
    days = build_daily_contributions(repo_root, since=args.since, until=args.until, commit_limit=args.limit)
    print(format_daily_summary(days))
    return 0


def _cmd_timeline(args: argparse.Namespace, repo_root: Path) -> int:
    days = build_daily_contributions(repo_root, since=args.since, until=args.until, commit_limit=args.limit)
    print(format_timeline(days))
    return 0


def _cmd_explain(args: argparse.Namespace, repo_root: Path) -> int:
    if args.sha:
        commits = get_commit_history(repo_root, limit=200, include_files=True)
        matched = [c for c in commits if c.sha.startswith(args.sha) or c.short_sha == args.sha]
        if not matched:
            print(f"Commit '{args.sha}' not found in recent history.")
            return 1
        print(explain_commit(matched[0]))
        return 0

    analysis = analyze_working_tree(repo_root)
    if not analysis.has_changes:
        print("Working tree is clean; nothing to explain.")
        return 0
    for grp in analysis.groups:
        print(explain_group(grp))
        print()
    return 0


def _cmd_quality(args: argparse.Namespace, repo_root: Path) -> int:
    commits = get_commit_history(repo_root, limit=args.limit)
    if not commits:
        print("No commits found to evaluate.")
        return 0

    results = [evaluate_commit_quality(c) for c in commits]
    avg = round(sum(r.score for r in results) / len(results), 1)
    conv = sum(1 for r in results if r.is_conventional)
    print(f"Commit Quality Audit ({len(results)} commit(s)): avg {avg}/100, {conv}/{len(results)} Conventional")
    for r in results:
        status = "OK" if r.score >= 85 else "WARN"
        print(f"  [{status:4s} {r.score:3d}/100] {r.sha} {r.subject}")
        for issue in r.issues:
            print(f"      - {issue}")
    return 0


def _cmd_report(args: argparse.Namespace, repo_root: Path) -> int:
    md = generate_markdown_report(
        repo_root,
        since=args.since,
        until=args.until,
        history_limit=args.limit,
    )
    if args.output:
        out_path = Path(args.output).resolve()
        out_path.write_text(md, encoding="utf-8")
        print(f"Report written to {out_path}")
    else:
        print(md)
    return 0


def _cmd_history(args: argparse.Namespace, repo_root: Path) -> int:
    commits = get_commit_history(
        repo_root,
        limit=args.limit,
        since=args.since,
        until=args.until,
        include_files=args.files,
    )
    if not commits:
        print("No commits found.")
        return 0
    for c in commits:
        print(f"{c.short_sha}  {c.author_date[:10]}  {c.author_name}  {c.subject}")
        if args.files and c.files:
            for f in c.files:
                print(f"    - {f}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-contrib",
        description="Git Contribution Management Workflow for commit quality, security hygiene, and verifiable history.",
    )
    parser.add_argument(
        "--repo",
        "-C",
        default=None,
        help="Target Git repository path (defaults to current working directory).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect repository, branches, remotes, and recent commits.")
    p_inspect.add_argument("--limit", type=int, default=10)

    sub.add_parser("analyze", help="Analyze staged, unstaged, and untracked changes and group into commits.")
    sub.add_parser("scan", help="Scan for secrets, credentials, temporary files, and generated artifacts.")

    p_test = sub.add_parser("test", help="Run relevant tests in the target repository.")
    p_test.add_argument("--test-cmd", default=None, help="Override detected test command.")

    p_commit = sub.add_parser("commit", help="Scan, test, and interactively approve each grouped commit.")
    p_commit.add_argument("--test-cmd", default=None, help="Override detected test command.")
    p_commit.add_argument("--skip-tests", action="store_true", help="Skip test execution before commit prompt.")

    p_push = sub.add_parser("push", help="Interactively approve and push current branch to a remote.")
    p_push.add_argument("--remote", default=None)
    p_push.add_argument("--branch", default=None)
    p_push.add_argument("--set-upstream", "-u", action="store_true")

    p_import = sub.add_parser("import", help="Import historical uncommitted work with corroborating evidence.")
    p_import.add_argument("--date", required=True, help="Actual historical work date (YYYY-MM-DD).")
    p_import.add_argument("--summary", required=True, help="Summary of the completed work.")
    p_import.add_argument("--files", nargs="+", required=True, help="Relative file paths in the target repository.")
    p_import.add_argument(
        "--evidence",
        nargs="+",
        required=True,
        help="Corroborating evidence (e.g., issue:PROJ-12 patch:fix.patch note:worklog). mtime alone is rejected.",
    )

    p_summary = sub.add_parser("summary", help="Show daily contribution summary.")
    p_summary.add_argument("--since", default=None)
    p_summary.add_argument("--until", default=None)
    p_summary.add_argument("--limit", type=int, default=200)

    p_timeline = sub.add_parser("timeline", help="Show chronological development timeline.")
    p_timeline.add_argument("--since", default=None)
    p_timeline.add_argument("--until", default=None)
    p_timeline.add_argument("--limit", type=int, default=200)

    p_explain = sub.add_parser("explain", help="Explain proposed commit groups or an existing commit.")
    p_explain.add_argument("sha", nargs="?", default=None, help="Optional commit SHA to explain.")

    p_quality = sub.add_parser("quality", help="Audit commit message quality.")
    p_quality.add_argument("--limit", type=int, default=20)

    p_report = sub.add_parser("report", help="Generate a full Markdown contribution and hygiene report.")
    p_report.add_argument("--since", default=None)
    p_report.add_argument("--until", default=None)
    p_report.add_argument("--limit", type=int, default=50)
    p_report.add_argument("--output", "-o", default=None, help="Write report to file path.")

    p_history = sub.add_parser("history", help="Show formatted commit history.")
    p_history.add_argument("--limit", type=int, default=20)
    p_history.add_argument("--since", default=None)
    p_history.add_argument("--until", default=None)
    p_history.add_argument("--files", action="store_true", help="Include changed files per commit.")

    p_sim = sub.add_parser(
        "simulate",
        help="Generate verified synthetic commits in an isolated demonstration repository.",
    )
    p_sim.add_argument("--start-date", required=True, help="Start date (YYYY-MM-DD).")
    p_sim.add_argument("--end-date", required=True, help="End date (YYYY-MM-DD).")
    p_sim.add_argument("--commits", type=int, default=10, help="Total synthetic commits to generate.")
    p_sim.add_argument(
        "--distribution",
        choices=["uniform", "weekdays", "bursty", "random"],
        default="uniform",
        help="Commit distribution strategy.",
    )
    p_sim.add_argument("--timezone", default="+00:00", help="Timezone offset (±HH:MM, e.g. +05:30).")
    p_sim.add_argument("--author-name", default="Git Time Machine Demo")
    p_sim.add_argument("--author-email", default="demo@synthetic.local")
    p_sim.add_argument(
        "--pattern",
        default="{type}({scope}): {action} {target} [synthetic]",
        help="Commit subject template.",
    )
    p_sim.add_argument("--seed", type=int, default=42, help="Random seed for reproducible distributions.")
    p_sim.add_argument(
        "--allow-duplicate-timestamps",
        action="store_true",
        help="Use identical timestamps for commits on the same day.",
    )
    p_sim.add_argument(
        "--committer-offset-seconds",
        type=int,
        default=0,
        help="Optional offset in seconds between AuthorDate and CommitterDate.",
    )
    p_sim.add_argument(
        "--output-dir",
        default=None,
        help="Isolated directory for the demonstration repository (defaults to a fresh temp directory).",
    )
    p_sim.add_argument("--json-out", default=None, help="Export simulation results to JSON.")
    p_sim.add_argument("--csv-out", default=None, help="Export simulated commits to CSV.")

    return parser


def _cmd_simulate(args: argparse.Namespace) -> int:
    out_dir = (
        Path(args.output_dir)
        if args.output_dir
        else Path(tempfile.mkdtemp(prefix="git-contrib-sim-"))
    )
    try:
        result = run_simulation(
            output_dir=out_dir,
            start_date=args.start_date,
            end_date=args.end_date,
            total_commits=args.commits,
            distribution=args.distribution,
            timezone=args.timezone,
            author_name=args.author_name,
            author_email=args.author_email,
            message_pattern=args.pattern,
            seed=args.seed,
            allow_duplicate_timestamps=args.allow_duplicate_timestamps,
            committer_offset_seconds=args.committer_offset_seconds,
        )
    except (SimulationError, GitError) as exc:
        print(f"Simulation error: {exc}", file=sys.stderr)
        return 1

    print(f"Synthetic Simulation Repository: {result.sim_repo}")
    print(
        f"Range: {result.start_date} .. {result.end_date} ({result.timezone}) | "
        f"Distribution: {result.distribution} | Commits: {result.actual_count}"
    )
    print(f"Verification: {'PASSED' if result.verified else 'FAILED'}")
    for note in result.verification_notes:
        print(f"  - {note}")
    print()
    print(render_calendar_heatmap(result.daily_counts, result.start_date, result.end_date))
    print("\nDaily Contribution Report:")
    for day, count in result.daily_counts.items():
        print(f"  {day}: {count} commit(s)")

    if args.json_out:
        jpath = export_simulation_json(result, Path(args.json_out))
        print(f"\nJSON exported to: {jpath}")
    if args.csv_out:
        cpath = export_simulation_csv(result, Path(args.csv_out))
        print(f"CSV exported to: {cpath}")

    return 0 if result.verified else 1


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    input_fn: Optional[Callable[[str], str]] = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "simulate":
        return _cmd_simulate(args)

    try:
        repo_root = resolve_repo_root(args.repo)
    except GitError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.command == "inspect":
            return _cmd_inspect(args, repo_root)
        if args.command == "analyze":
            return _cmd_analyze(args, repo_root)
        if args.command == "scan":
            return _cmd_scan(args, repo_root)
        if args.command == "test":
            return _cmd_test(args, repo_root)
        if args.command == "commit":
            return _cmd_commit(args, repo_root, input_fn=input_fn)
        if args.command == "push":
            return _cmd_push(args, repo_root, input_fn=input_fn)
        if args.command == "import":
            return _cmd_import(args, repo_root)
        if args.command == "summary":
            return _cmd_summary(args, repo_root)
        if args.command == "timeline":
            return _cmd_timeline(args, repo_root)
        if args.command == "explain":
            return _cmd_explain(args, repo_root)
        if args.command == "quality":
            return _cmd_quality(args, repo_root)
        if args.command == "report":
            return _cmd_report(args, repo_root)
        if args.command == "history":
            return _cmd_history(args, repo_root)
    except GitError as exc:
        print(f"Git error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

