"""Isolated end-to-end tests for the git-contrib CLI."""

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from git_contrib.cli import build_parser, main
from git_contrib.git_ops import get_commit_history


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> None:
    _git(path, "init")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")


class EndToEndTests(unittest.TestCase):
    def test_no_yes_bypass_flag_exists(self) -> None:
        parser = build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["commit", "--yes"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["push", "--yes"])

    def test_full_isolated_workflow_and_target_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            remote_dir = base / "remote.git"
            remote_dir.mkdir()
            _git(remote_dir, "init", "--bare")

            repo = base / "target_repo"
            repo.mkdir()
            _init_repo(repo)
            _git(repo, "remote", "add", "origin", str(remote_dir))

            # Create initial commit
            (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n.git-contrib/\n", encoding="utf-8")
            (repo / "README.md").write_text("# Target Repo\n", encoding="utf-8")
            _git(repo, "add", ".gitignore", "README.md")
            _git(repo, "commit", "-m", "docs(readme): initial readme")

            # Add unrelated changes: feature + test + doc
            (repo / "src").mkdir()
            (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom src.calc import add\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(1, 2), 3)\n",
                encoding="utf-8",
            )
            (repo / "README.md").write_text("# Target Repo\n\nUpdated docs.\n", encoding="utf-8")

            # 1. Inspect & Analyze
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(repo), "inspect"])
            self.assertEqual(rc, 0)
            self.assertIn(str(repo.resolve()), buf.getvalue())

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(repo), "analyze"])
            self.assertEqual(rc, 0)
            self.assertIn("3 commit group(s)", buf.getvalue())

            # 2. Commit rejected when non-interactive / declined
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(repo), "commit"], input_fn=lambda _: "n")
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(len(get_commit_history(repo)), 1)

            # 3. Commit approved interactively for all 3 groups
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(repo), "commit"], input_fn=lambda _: "y")
            self.assertEqual(rc, 0, buf.getvalue())
            history = get_commit_history(repo)
            self.assertEqual(len(history), 4)  # 1 initial + 3 grouped commits

            # 4. Push declined then approved
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_declined = main(["--repo", str(repo), "push"], input_fn=lambda _: "n")
            self.assertEqual(rc_declined, 1)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_pushed = main(["--repo", str(repo), "push", "-u"], input_fn=lambda _: "y")
            self.assertEqual(rc_pushed, 0)

            # 5. Summary, Timeline, Quality, Explain, History, Report
            for cmd in (["summary"], ["timeline"], ["quality"], ["history", "--files"], ["explain", history[0].short_sha]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = main(["--repo", str(repo), *cmd])
                self.assertEqual(rc, 0, f"Command failed: {cmd}")

            report_file = base / "out.md"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(repo), "report", "--output", str(report_file)])
            self.assertEqual(rc, 0)
            self.assertTrue(report_file.is_file())
            self.assertIn("Daily Contributions", report_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
