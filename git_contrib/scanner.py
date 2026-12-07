"""Secret, credential, temporary file, and generated artifact scanner.

SECURITY INVARIANT: Detected secret values are NEVER stored in findings,
printed to terminal output, or written to logs.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, Sequence

from .git_ops import get_status_entries


@dataclass(frozen=True)
class ScanFinding:
    """A single security or hygiene finding without any raw secret value."""

    rule_id: str
    category: str  # "secret", "credential_file", "temp_file", "generated_file"
    severity: str  # "high", "medium", "low"
    path: str
    line_number: int | None
    message: str
    fingerprint: str  # Non-reversible hash prefix for safe allowlisting


@dataclass
class ScanReport:
    """Aggregated scan results for a repository."""

    findings: list[ScanFinding] = field(default_factory=list)
    suppressed_count: int = 0

    @property
    def has_blocking_issues(self) -> bool:
        return any(f.severity in ("high", "medium") for f in self.findings)

    def format_finding(self, finding: ScanFinding) -> str:
        loc = f"{finding.path}:{finding.line_number}" if finding.line_number else finding.path
        return (
            f"[{finding.severity.upper()}] {finding.rule_id} at {loc} - "
            f"{finding.message} [fingerprint: {finding.fingerprint}]"
        )


_SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "Potential AWS access key ID"),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), "Potential GitHub personal/app token"),
    ("github-fine-grained", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "Potential GitHub fine-grained token"),
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "Potential Slack token"),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), "Potential Google API key"),
    ("stripe-secret-key", re.compile(r"\bsk_live_[0-9a-zA-Z]{20,}\b"), "Potential Stripe live secret key"),
    ("private-key-header", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), "Private key block header"),
    (
        "generic-secret-assignment",
        re.compile(
            r"(?i)\b(?:api_key|apikey|secret_key|access_token|auth_token|private_key|password|passwd|db_password)\b"
            r"\s*[:=]\s*['\"]([A-Za-z0-9+/=_\-.$!@#%^&*]{8,})['\"]"
        ),
        "Hardcoded credential or secret assignment",
    ),
    (
        "bearer-token",
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{20,}=*\b"),
        "Hardcoded Bearer token",
    ),
]

_INLINE_IGNORE_RE = re.compile(r"(?:#|//)\s*git-contrib:ignore=([a-zA-Z0-9_:,.-]+)")

_CREDENTIAL_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".env.staging",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "credentials.json",
    "service-account.json",
    ".npmrc",
    ".pypirc",
    ".netrc",
}
_CREDENTIAL_EXTS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}

_TEMP_EXTS = {".tmp", ".temp", ".bak", ".swp", ".swo", ".orig", ".rej", ".log"}
_TEMP_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}

_GENERATED_DIRS = {
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    "coverage",
    "htmlcov",
}
_GENERATED_EXTS = {".pyc", ".pyo", ".pyd", ".class", ".o", ".obj", ".exe", ".dll", ".so", ".dylib"}


def _fingerprint(rule_id: str, path: str, matched_text: str) -> str:
    """Compute a non-reversible fingerprint so false positives can be allowlisted safely."""
    digest = hashlib.sha256(f"{rule_id}:{path}:{matched_text}".encode("utf-8", errors="replace")).hexdigest()
    return f"{rule_id}:{digest[:12]}"


def _load_ignore_rules(repo_root: Path) -> tuple[list[str], set[str]]:
    """Load `.git-contrib-ignore` path globs and fingerprint suppressions."""
    ignore_file = repo_root / ".git-contrib-ignore"
    path_globs: list[str] = []
    fingerprints: set[str] = set()
    if not ignore_file.is_file():
        return path_globs, fingerprints

    for raw_line in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("fingerprint:"):
            fp = line.split(":", 1)[1].strip()
            if fp:
                fingerprints.add(fp)
        elif line.startswith("path:"):
            pat = line.split(":", 1)[1].strip()
            if pat:
                path_globs.append(pat)
        else:
            path_globs.append(line)
    return path_globs, fingerprints


def _is_path_ignored(path_str: str, path_globs: Sequence[str]) -> bool:
    norm = path_str.replace("\\", "/")
    return any(fnmatch.fnmatch(norm, pat) for pat in path_globs)


def _extract_inline_ignored_targets(line: str) -> set[str]:
    """Extract explicitly scoped rule IDs or fingerprints from inline ignore comments."""
    targets: set[str] = set()
    for match in _INLINE_IGNORE_RE.finditer(line):
        for item in match.group(1).split(","):
            cleaned = item.strip()
            if cleaned:
                targets.add(cleaned)
    return targets


def scan_paths(repo_root: Path, paths: Sequence[str] | None = None) -> ScanReport:
    """Scan specified paths (or all changed/untracked paths in the repo)."""
    if paths is None:
        entries = get_status_entries(repo_root)
        target_paths = [e.path for e in entries if e.worktree_status != "D" and e.index_status != "D"]
    else:
        target_paths = list(paths)

    path_globs, ignored_fps = _load_ignore_rules(repo_root)
    findings: list[ScanFinding] = []
    suppressed = 0

    for rel_path in target_paths:
        if _is_path_ignored(rel_path, path_globs):
            suppressed += 1
            continue

        norm = rel_path.replace("\\", "/")
        p = PurePosixPath(norm)
        name_lower = p.name.lower()
        ext_lower = p.suffix.lower()
        parts_lower = {part.lower() for part in p.parts}

        # 1. Credential files
        if (name_lower in _CREDENTIAL_FILENAMES or ext_lower in _CREDENTIAL_EXTS) and not name_lower.endswith(".example"):
            fp = _fingerprint("credential-file", norm, name_lower)
            if fp in ignored_fps:
                suppressed += 1
            else:
                findings.append(
                    ScanFinding(
                        rule_id="credential-file",
                        category="credential_file",
                        severity="high",
                        path=norm,
                        line_number=None,
                        message="Sensitive credential or key file should not be committed",
                        fingerprint=fp,
                    )
                )

        # 2. Temporary files
        if name_lower in _TEMP_NAMES or ext_lower in _TEMP_EXTS:
            fp = _fingerprint("temp-file", norm, name_lower)
            if fp in ignored_fps:
                suppressed += 1
            else:
                findings.append(
                    ScanFinding(
                        rule_id="temp-file",
                        category="temp_file",
                        severity="medium",
                        path=norm,
                        line_number=None,
                        message="Temporary or editor backup file detected",
                        fingerprint=fp,
                    )
                )

        # 3. Accidental generated files/directories
        if (parts_lower & _GENERATED_DIRS) or ext_lower in _GENERATED_EXTS:
            fp = _fingerprint("generated-artifact", norm, norm)
            if fp in ignored_fps:
                suppressed += 1
            else:
                findings.append(
                    ScanFinding(
                        rule_id="generated-artifact",
                        category="generated_file",
                        severity="medium",
                        path=norm,
                        line_number=None,
                        message="Generated build or cache artifact detected",
                        fingerprint=fp,
                    )
                )

        # 4. Content secret scan (text files only, size-capped)
        full_path = repo_root / rel_path
        if not full_path.is_file():
            continue
        try:
            if full_path.stat().st_size > 2 * 1024 * 1024:
                continue
            raw_bytes = full_path.read_bytes()
        except OSError:
            continue

        if b"\x00" in raw_bytes:
            continue  # Skip binary files

        text = raw_bytes.decode("utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            inline_targets = _extract_inline_ignored_targets(line)
            for rule_id, pattern, description in _SECRET_PATTERNS:
                for match in pattern.finditer(line):
                    matched_val = match.group(1) if match.lastindex else match.group(0)
                    fp = _fingerprint(rule_id, norm, matched_val)
                    if rule_id in inline_targets or fp in inline_targets or fp in ignored_fps:
                        suppressed += 1
                        continue
                    findings.append(
                        ScanFinding(
                            rule_id=rule_id,
                            category="secret",
                            severity="high",
                            path=norm,
                            line_number=line_no,
                            message=f"{description} (value redacted)",
                            fingerprint=fp,
                        )
                    )

    return ScanReport(findings=findings, suppressed_count=suppressed)

