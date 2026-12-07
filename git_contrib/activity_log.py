"""Development activity log and verifiable historical work importer.

INTEGRITY INVARIANTS:
- Never fabricate historical activity or manipulate timestamps.
- Filesystem modification timestamps (mtime/ctime) alone are NEVER accepted as
  proof of historical work; corroborating evidence is strictly required.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Optional, Sequence


class ActivityLogError(ValueError):
    """Raised when an activity log or historical import fails validation."""


_TIMESTAMP_ONLY_EVIDENCE_PREFIXES = ("mtime", "ctime", "atime", "fs_mtime", "filesystem")


@dataclass
class ActivityEntry:
    """A single recorded development activity item."""

    work_date: str  # YYYY-MM-DD
    recorded_at: str  # ISO-8601 UTC timestamp of when this entry was recorded
    source: str  # "commit", "worklog", "historical-import"
    summary: str
    files: list[str] = field(default_factory=list)
    commit_sha: Optional[str] = None
    evidence: list[str] = field(default_factory=list)


def get_log_path(repo_root: Path) -> Path:
    """Return the path to the repository-local activity log."""
    return repo_root / ".git-contrib" / "activity-log.jsonl"


def validate_work_date(work_date: str, *, today: Optional[date] = None) -> date:
    """Parse YYYY-MM-DD and reject future dates."""
    try:
        parsed = date.fromisoformat(work_date.strip())
    except ValueError as exc:
        raise ActivityLogError(f"Invalid work date '{work_date}'. Expected YYYY-MM-DD.") from exc

    ref_today = today or datetime.now().date()
    if parsed > ref_today:
        raise ActivityLogError(
            f"Refusing future work date '{work_date}' (today is {ref_today.isoformat()})."
        )
    return parsed


def _is_timestamp_only_evidence(item: str) -> bool:
    norm = item.strip().lower()
    if not norm:
        return True
    prefix = norm.split(":", 1)[0].strip()
    return prefix in _TIMESTAMP_ONLY_EVIDENCE_PREFIXES or norm in {
        "file mtime",
        "filesystem timestamp",
        "timestamp",
    }


def validate_corroborating_evidence(
    repo_root: Path,
    evidence: Sequence[str],
) -> list[str]:
    """Ensure historical imports have real corroborating evidence beyond mtime."""
    cleaned = [e.strip() for e in evidence if e and e.strip()]
    if not cleaned:
        raise ActivityLogError(
            "Historical import requires corroborating evidence (e.g., "
            "'issue:PROJ-12', 'patch:work.patch', 'ci:run-123', 'note:meeting-notes')."
        )

    non_timestamp = [e for e in cleaned if not _is_timestamp_only_evidence(e)]
    if not non_timestamp:
        raise ActivityLogError(
            "Filesystem modification timestamps alone are not valid proof of historical work. "
            "Provide corroborating evidence such as an issue/PR reference, patch file, CI log, or work note."
        )

    # Verify any file-backed evidence references actually exist
    for item in non_timestamp:
        if ":" in item:
            kind, ref = item.split(":", 1)
            if kind.strip().lower() in ("patch", "file", "artifact", "log"):
                ref_path = (repo_root / ref.strip()).resolve()
                if not ref_path.exists():
                    raise ActivityLogError(
                        f"Referenced evidence file does not exist: {ref.strip()}"
                    )
    return cleaned


def append_activity(repo_root: Path, entry: ActivityEntry) -> Path:
    """Append an ActivityEntry to the repository's JSONL activity log."""
    validate_work_date(entry.work_date)
    log_path = get_log_path(repo_root)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
    return log_path


def load_activities(repo_root: Path) -> list[ActivityEntry]:
    """Load all activity entries from the repository's JSONL log."""
    log_path = get_log_path(repo_root)
    if not log_path.is_file():
        return []
    entries: list[ActivityEntry] = []
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            entries.append(
                ActivityEntry(
                    work_date=data["work_date"],
                    recorded_at=data["recorded_at"],
                    source=data.get("source", "worklog"),
                    summary=data.get("summary", ""),
                    files=list(data.get("files", [])),
                    commit_sha=data.get("commit_sha"),
                    evidence=list(data.get("evidence", [])),
                )
            )
        except (json.JSONDecodeError, KeyError):
            continue
    return entries


def record_commit_activity(
    repo_root: Path,
    *,
    commit_sha: str,
    summary: str,
    files: Sequence[str],
    work_date: Optional[str] = None,
    evidence: Sequence[str] = (),
    source: str = "commit",
) -> ActivityEntry:
    """Record a completed commit in the development activity log."""
    actual_date = work_date or datetime.now().date().isoformat()
    validate_work_date(actual_date)
    entry = ActivityEntry(
        work_date=actual_date,
        recorded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        source=source,
        summary=summary,
        files=list(files),
        commit_sha=commit_sha,
        evidence=list(evidence),
    )
    append_activity(repo_root, entry)
    return entry


def prepare_historical_import(
    repo_root: Path,
    *,
    work_date: str,
    files: Sequence[str],
    summary: str,
    evidence: Sequence[str],
    today: Optional[date] = None,
) -> ActivityEntry:
    """Validate and prepare a historical work import entry.

    Requires:
    - Valid non-future `work_date` (YYYY-MM-DD)
    - Existing target `files` inside `repo_root`
    - Corroborating `evidence` beyond filesystem modification timestamps
    """
    validate_work_date(work_date, today=today)
    if not summary.strip():
        raise ActivityLogError("Historical import requires a non-empty summary.")
    if not files:
        raise ActivityLogError("Historical import requires at least one file.")

    verified_files: list[str] = []
    for rel in files:
        target = (repo_root / rel).resolve()
        try:
            target.relative_to(repo_root.resolve())
        except ValueError as exc:
            raise ActivityLogError(f"File '{rel}' is outside target repository '{repo_root}'.") from exc
        if not target.exists():
            raise ActivityLogError(f"Cannot import missing file '{rel}'.")
        verified_files.append(rel.replace("\\", "/"))

    verified_evidence = validate_corroborating_evidence(repo_root, evidence)

    return ActivityEntry(
        work_date=work_date.strip(),
        recorded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        source="historical-import",
        summary=summary.strip(),
        files=verified_files,
        commit_sha=None,
        evidence=verified_evidence,
    )

