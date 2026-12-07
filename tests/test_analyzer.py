"""Unit tests for change analysis, commit grouping, and commit quality."""

import unittest

from git_contrib.analyzer import FileChange, group_changes
from git_contrib.commit_msg import evaluate_commit_quality, generate_commit_message
from git_contrib.git_ops import CommitRecord


class AnalyzerTests(unittest.TestCase):
    def test_groups_unrelated_changes_separately(self) -> None:
        changes = [
            FileChange(path="src/auth/login.py", state="unstaged", change_kind="modified", category="feat", scope="auth", added_lines=12, deleted_lines=2),
            FileChange(path="tests/test_login.py", state="untracked", change_kind="untracked", category="test", scope="login", added_lines=20, deleted_lines=0),
            FileChange(path="README.md", state="staged", change_kind="modified", category="docs", scope="docs", added_lines=5, deleted_lines=1),
        ]
        groups = group_changes(changes)
        self.assertEqual(len(groups), 3)
        types = [g.commit_type for g in groups]
        self.assertEqual(types, ["feat", "test", "docs"])

    def test_generate_conventional_commit_message(self) -> None:
        changes = [
            FileChange(path="git_contrib/scanner.py", state="staged", change_kind="added", category="feat", scope="scanner", added_lines=50, deleted_lines=0),
        ]
        groups = group_changes(changes)
        msg = generate_commit_message(groups[0])
        first_line = msg.splitlines()[0]
        self.assertTrue(first_line.startswith("feat(scanner): add scanner.py"))
        self.assertLessEqual(len(first_line), 72)

    def test_evaluate_commit_quality(self) -> None:
        good = CommitRecord(
            sha="111111111111",
            short_sha="1111111",
            author_name="Dev",
            author_email="dev@example.com",
            author_date="2026-12-01T10:00:00+00:00",
            committer_date="2026-12-01T10:00:00+00:00",
            subject="feat(api): add rate limiting middleware",
        )
        res_good = evaluate_commit_quality(good)
        self.assertTrue(res_good.is_conventional)
        self.assertEqual(res_good.score, 100)

        bad = CommitRecord(
            sha="222222222222",
            short_sha="2222222",
            author_name="Dev",
            author_email="dev@example.com",
            author_date="2026-12-01T10:00:00+00:00",
            committer_date="2026-12-01T10:00:00+00:00",
            subject="wip",
        )
        res_bad = evaluate_commit_quality(bad)
        self.assertFalse(res_bad.is_conventional)
        self.assertLess(res_bad.score, 50)


if __name__ == "__main__":
    unittest.main()

