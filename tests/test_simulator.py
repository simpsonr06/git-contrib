"""Unit and integration tests for the synthetic Git history simulator."""

import csv
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from git_contrib.cli import main
from git_contrib.simulator import (
    SIM_MARKER_FILENAME,
    SimulationError,
    export_simulation_csv,
    export_simulation_json,
    render_calendar_heatmap,
    run_simulation,
    validate_date_range,
    validate_timezone,
)


class SimulatorTests(unittest.TestCase):
    def test_leap_year_and_date_boundary_validation(self) -> None:
        # 2024 is a leap year
        s, e = validate_date_range("2024-02-28", "2024-03-01")
        self.assertEqual((s.isoformat(), e.isoformat()), ("2024-02-28", "2024-03-01"))

        # 2023 is not a leap year
        with self.assertRaises(SimulationError):
            validate_date_range("2023-02-29", "2023-03-01")

        # End before start
        with self.assertRaises(SimulationError):
            validate_date_range("2024-05-10", "2024-05-01")

    def test_timezone_validation(self) -> None:
        self.assertEqual(validate_timezone("+05:30"), "+05:30")
        self.assertEqual(validate_timezone("-08:00"), "-08:00")
        self.assertEqual(validate_timezone("Z"), "+00:00")
        with self.assertRaises(SimulationError):
            validate_timezone("+25:00")

    def test_leap_year_timezone_and_duplicate_timestamps_e2e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sim_dir = Path(tmp) / "sim_leap"
            res = run_simulation(
                output_dir=sim_dir,
                start_date="2024-02-28",
                end_date="2024-03-01",
                total_commits=6,
                distribution="uniform",
                timezone="+05:30",
                allow_duplicate_timestamps=True,
                committer_offset_seconds=45,
            )
            self.assertTrue(res.verified, res.verification_notes)
            self.assertEqual(res.actual_count, 6)
            self.assertIn("2024-02-29", res.daily_counts)

            # Confirm duplicate timestamps and +05:30 timezone offset in actual commits
            author_dates = [c["author_date"] for c in res.commits]
            committer_dates = [c["committer_date"] for c in res.commits]
            self.assertTrue(all(d.endswith("+05:30") for d in author_dates))
            self.assertTrue(all(d.endswith("+05:30") for d in committer_dates))
            self.assertLess(len(set(author_dates)), len(author_dates))
            self.assertTrue((sim_dir / SIM_MARKER_FILENAME).is_file())

    def test_distributions_and_exports(self) -> None:
        for dist in ("uniform", "weekdays", "bursty", "random"):
            with tempfile.TemporaryDirectory() as tmp:
                sim_dir = Path(tmp) / f"sim_{dist}"
                res = run_simulation(
                    output_dir=sim_dir,
                    start_date="2025-01-06",
                    end_date="2025-01-12",
                    total_commits=5,
                    distribution=dist,
                    timezone="-05:00",
                    seed=123,
                )
                self.assertTrue(res.verified)
                self.assertEqual(res.actual_count, 5)
                if dist == "weekdays":
                    # 2025-01-11 (Sat) and 2025-01-12 (Sun) should have 0 commits
                    self.assertNotIn("2025-01-11", res.daily_counts)
                    self.assertNotIn("2025-01-12", res.daily_counts)

                heatmap = render_calendar_heatmap(res.daily_counts, res.start_date, res.end_date)
                self.assertIn("Calendar Heatmap", heatmap)

                jpath = export_simulation_json(res, Path(tmp) / "out.json")
                cpath = export_simulation_csv(res, Path(tmp) / "out.csv")
                jdata = json.loads(jpath.read_text(encoding="utf-8"))
                self.assertEqual(jdata["actual_count"], 5)
                with cpath.open("r", encoding="utf-8", newline="") as fh:
                    rows = list(csv.DictReader(fh))
                self.assertEqual(len(rows), 5)

    def test_refuses_genuine_git_repo_and_blocks_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            genuine = Path(tmp) / "genuine_repo"
            genuine.mkdir()
            subprocess.run(["git", "-C", str(genuine), "init"], check=True, capture_output=True)

            # Simulator must refuse to run inside a genuine repo without marker
            with self.assertRaises(SimulationError):
                run_simulation(
                    output_dir=genuine,
                    start_date="2025-02-01",
                    end_date="2025-02-03",
                    total_commits=2,
                )

            # Even if a simulation repo has a remote added manually, `git-contrib push` must refuse
            sim_dir = Path(tmp) / "sim_repo"
            run_simulation(
                output_dir=sim_dir,
                start_date="2025-02-01",
                end_date="2025-02-03",
                total_commits=2,
            )
            subprocess.run(
                ["git", "-C", str(sim_dir), "remote", "add", "origin", "https://example.com/nope.git"],
                check=True,
                capture_output=True,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--repo", str(sim_dir), "push"], input_fn=lambda _: "y")
            self.assertEqual(rc, 1)
            self.assertIn("Refusing to push a synthetic simulation repository", buf.getvalue())

    def test_cli_simulate_command_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sim_dir = Path(tmp) / "cli_sim"
            json_out = Path(tmp) / "sim.json"
            csv_out = Path(tmp) / "sim.csv"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main([
                    "simulate",
                    "--start-date", "2024-02-28",
                    "--end-date", "2024-03-02",
                    "--commits", "4",
                    "--distribution", "uniform",
                    "--timezone", "+02:00",
                    "--output-dir", str(sim_dir),
                    "--json-out", str(json_out),
                    "--csv-out", str(csv_out),
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn("Verification: PASSED", buf.getvalue())
            self.assertIn("Calendar Heatmap", buf.getvalue())
            self.assertTrue(json_out.is_file())
            self.assertTrue(csv_out.is_file())


if __name__ == "__main__":
    unittest.main()
