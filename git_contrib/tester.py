"""Test runner detection, execution, and explicit interactive approval gates."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence


@dataclass(frozen=True)
class TestResult:
    """Result of running a repository's test suite."""

    executed: bool
    passed: bool
    command: str
    returncode: int
    output: str


def detect_test_command(repo_root: Path) -> Optional[list[str]]:
    """Detect the primary test runner for `repo_root`, if any."""
    # Python projects
    if (repo_root / "pyproject.toml").is_file() or (repo_root / "pytest.ini").is_file():
        if (repo_root / "tests").is_dir():
            if importlib.util.find_spec("pytest") is not None:
                return [sys.executable, "-m", "pytest", "-q"]
            return [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    if (repo_root / "tests").is_dir() and any((repo_root / "tests").glob("test_*.py")):
        return [sys.executable, "-m", "unittest", "discover", "-s", "tests"]

    # Node.js projects
    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
            scripts = data.get("scripts", {})
            test_script = scripts.get("test", "")
            if test_script and "no test specified" not in test_script.lower():
                return ["npm", "test"]
        except (json.JSONDecodeError, OSError):
            pass

    # Rust / Go
    if (repo_root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    if (repo_root / "go.mod").is_file():
        return ["go", "test", "./..."]

    return None


def run_tests(
    repo_root: Path,
    *,
    custom_command: Optional[str] = None,
) -> TestResult:
    """Execute the detected or custom test command inside `repo_root`."""
    if custom_command:
        cmd: Sequence[str] = shlex.split(custom_command, posix=False)
    else:
        detected = detect_test_command(repo_root)
        if not detected:
            return TestResult(
                executed=False,
                passed=True,
                command="(none detected)",
                returncode=0,
                output="No test suite detected in target repository.",
            )
        cmd = detected

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)

    proc = subprocess.run(
        list(cmd),
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return TestResult(
        executed=True,
        passed=proc.returncode == 0,
        command=" ".join(cmd),
        returncode=proc.returncode,
        output=combined,
    )


def require_interactive_approval(
    prompt_message: str,
    *,
    input_fn: Optional[Callable[[str], str]] = None,
) -> bool:
    """Require explicit interactive approval; never silently bypass."""
    if input_fn is None:
        if not sys.stdin or not sys.stdin.isatty():
            return False
        reader = input
    else:
        reader = input_fn

    try:
        answer = reader(f"{prompt_message} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")
