# Git Contribution Management Workflow (`git-contrib`)

A safe, zero-dependency Python 3.10+ CLI workflow for improving Git commit quality, maintaining accurate daily contribution records, and preventing accidental secret or artifact commits.

## Key Guarantees

- **Target-Repo Isolation**: Every command resolves the repository from `--repo` / `-C` or your current working directory (`Path.cwd()`), never accidentally operating on the toolkit's own repository.
- **Explicit Interactive Approval**: `commit` and `push` require interactive `y/N` confirmation for every individual commit and push. There is no `--yes` bypass.
- **Non-Destructive Git History**: Never runs `reset --hard`, `push --force`, `clean -fd`, `rebase`, or `filter-branch`.
- **Zero Secret Exposure**: Detected secret values are never printed to terminal output or written to logs. False positives can be suppressed safely via `.git-contrib-ignore` or `# git-contrib:ignore`.
- **Honest Historical Imports**: Filesystem modification timestamps (`mtime`) alone are never accepted as proof of historical work. Corroborating evidence is strictly required, and future dates are rejected.

## Installation (Windows PowerShell)

```powershell
# From the toolkit directory
pip install -e .

# Verify CLI availability from any directory
git-contrib --help
```

## Windows PowerShell Usage

Run commands inside any target repository, or pass `--repo` (`-C`):

```powershell
# 1. Inspect current repository, branches, remotes, and recent history
git-contrib inspect

# 2. Target a different repository explicitly
git-contrib --repo "D:\Projects\my-app" inspect

# 3. Scan staged, unstaged, and untracked files for secrets and artifacts
git-contrib scan

# 4. Analyze changes and preview Conventional Commit groups
git-contrib analyze

# 5. Explain proposed commit groups (or explain an existing commit SHA)
git-contrib explain
git-contrib explain a1b2c3d

# 6. Run relevant project tests
git-contrib test

# 7. Interactively approve and create grouped commits (logs to .git-contrib/activity-log.jsonl)
git-contrib commit

# 8. Interactively approve and push to a remote
git-contrib push

# 9. Audit commit message quality
git-contrib quality --limit 20

# 10. View daily contribution summary, timeline, history, or Markdown report
git-contrib summary
git-contrib timeline
git-contrib history --files
git-contrib report --output CONTRIBUTION_REPORT.md
```

## Importing Historical Uncommitted Work

To record previously completed, uncommitted work with its actual historical date, provide corroborating evidence (such as an issue/PR reference, a patch file, CI run ID, or work note). Filesystem `mtime` alone is rejected:

```powershell
git-contrib import `
  --date 2026-11-18 `
  --summary "Implement CSV export helper" `
  --files src/export.py tests/test_export.py `
  --evidence "issue:APP-42" "note:sprint-14-log"
```

## Handling False Positives in Secret Scanning

`git-contrib scan` prints only the rule ID, file, line number, and a non-reversible `fingerprint`. Never paste secrets into ignore files.

### Suppression Syntax & Security Implications

- **Inline rule- or fingerprint-scoped suppression** (preferred for single lines):
  Add `# git-contrib:ignore=<rule_id>` or `# git-contrib:ignore=<fingerprint>` (or `// git-contrib:ignore=...`).
  - Bare `# git-contrib:ignore` without a target rule or fingerprint is **ignored** so an inline comment cannot accidentally hide unrelated credentials on the same line.
  - Multiple targets may be comma-separated (`# git-contrib:ignore=rule1,rule2`).
- **Repository `.git-contrib-ignore` file**:
  ```text
  fingerprint:generic-secret-assignment:a1b2c3d4e5f6
  ```
  - Prefer `fingerprint:<rule_id>:<hash>` over `path:<glob>` so that only the exact verified string is suppressed. Using `path:tests/**` is discouraged because it would blind the scanner to real credentials accidentally added to test files.

### No Automatic Content-Based Placeholder Suppression

`git-contrib scan` never suppresses credentials based on their value alone (including repeated characters, `changeme`, `replace_me`, or words like `dummy`, `example`, or `test`). Any intentional synthetic fixture must be suppressed explicitly using its exact fingerprint in `.git-contrib-ignore` or a scoped inline `# git-contrib:ignore=<rule_id|fingerprint>` comment.

## Synthetic History Simulation (`simulate`)

`git-contrib simulate` generates verified synthetic commits in an **isolated demonstration repository** (marked with `.git-contrib-sim-marker.json`) to demonstrate timestamp handling, calendar heatmaps, and export reporting without touching any genuine repository.

```powershell
# Generate 12 weekday-distributed synthetic commits across a leap-year boundary
python -m git_contrib.cli simulate `
  --start-date 2024-02-26 `
  --end-date 2024-03-03 `
  --commits 12 `
  --distribution weekdays `
  --timezone "+05:30" `
  --output-dir "D:\Temp\git-contrib-demo" `
  --json-out "D:\Temp\sim-report.json" `
  --csv-out "D:\Temp\sim-commits.csv"
```

### Simulation Options & Limitations

- **Distributions**: `uniform`, `weekdays`, `bursty`, `random` (deterministic via `--seed`).
- **Timestamps**: Supports configurable `--timezone` (`±HH:MM`), `--allow-duplicate-timestamps`, and `--committer-offset-seconds`.
- **Safety Boundaries**:
  - Refuses to run inside any existing Git repository that lacks `.git-contrib-sim-marker.json`, or any repository with a configured remote.
  - `git-contrib push` refuses to push any repository containing `.git-contrib-sim-marker.json`.
  - All generated files (`sim_data/*`) and commit bodies are explicitly labelled `[SYNTHETIC SIMULATION]`.


