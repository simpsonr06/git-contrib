"""Unit tests for activity log and verifiable historical import rules."""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from git_contrib.activity_log import (
    ActivityLogError,
    append_activity,
    load_activities,
    prepare_historical_import,
)


class ActivityLogTests(unittest.TestCase):
    def test_rejects_future_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work.py").write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(ActivityLogError):
                prepare_historical_import(
                    root,
                    work_date="2099-01-01",
                    files=["work.py"],
                    summary="Future work",
                    evidence=["issue:PROJ-1"],
                    today=date(2026, 12, 7),
                )

    def test_rejects_mtime_only_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work.py").write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(ActivityLogError):
                prepare_historical_import(
                    root,
                    work_date="2026-11-10",
                    files=["work.py"],
                    summary="Completed work",
                    evidence=["mtime:2026-11-10"],
                    today=date(2026, 12, 7),
                )

    def test_rejects_missing_evidence_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work.py").write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(ActivityLogError):
                prepare_historical_import(
                    root,
                    work_date="2026-11-10",
                    files=["work.py"],
                    summary="Completed work",
                    evidence=["patch:nonexistent.patch"],
                    today=date(2026, 12, 7),
                )

    def test_accepts_corroborated_historical_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work.py").write_text("print(1)\n", encoding="utf-8")
            (root / "notes.patch").write_text("--- a\n+++ b\n", encoding="utf-8")
            entry = prepare_historical_import(
                root,
                work_date="2026-11-10",
                files=["work.py"],
                summary="Add historical work module",
                evidence=["issue:PROJ-42", "patch:notes.patch"],
                today=date(2026, 12, 7),
            )
            append_activity(root, entry)
            loaded = load_activities(root)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].work_date, "2026-11-10")
            self.assertEqual(loaded[0].source, "historical-import")


if __name__ == "__main__":
    unittest.main()

