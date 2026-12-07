"""Unit and security regression tests for secret, credential, temp, and artifact scanning."""

import tempfile
import unittest
from pathlib import Path

from git_contrib.scanner import scan_paths


class ScannerTests(unittest.TestCase):
    def test_detects_secrets_without_exposing_value(self) -> None:
        secret_val = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "config.py"
            target.write_text(f'TOKEN = "{secret_val}"\n', encoding="utf-8")

            report = scan_paths(root, ["config.py"])
            self.assertTrue(report.has_blocking_issues)
            self.assertGreaterEqual(len(report.findings), 1)
            for finding in report.findings:
                formatted = report.format_finding(finding)
                self.assertNotIn(secret_val, formatted)
                self.assertNotIn(secret_val, finding.message)
                self.assertNotIn(secret_val, finding.fingerprint)

    def test_flags_weak_and_placeholder_credentials_without_suppression(self) -> None:
        """No automatic content-based suppression for repeated chars, changeme, replace_me, or dummy/example/test."""
        cases = [
            ("generic-secret-assignment", 'password = "aaaaaaaaaaaa"\n', "aaaaaaaaaaaa"),
            ("generic-secret-assignment", 'password = "changeme"\n', "changeme"),
            ("generic-secret-assignment", 'password = "replace_me"\n', "replace_me"),
            ("github-token", 'GH = "ghp_Dummy9876543210abcdefghijklmnopqrstuvwxyz"\n', "ghp_Dummy9876543210abcdefghijklmnopqrstuvwxyz"),
            ("aws-access-key", 'AWS = "AKIAIOSFODNN7EXAMPLE"\n', "AKIAIOSFODNN7EXAMPLE"),
            ("generic-secret-assignment", 'password = "my_test_dummy_example_secret_123"\n', "my_test_dummy_example_secret_123"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx, (expected_rule, content, raw_secret) in enumerate(cases):
                fpath = root / f"case_{idx}.py"
                fpath.write_text(content, encoding="utf-8")
                report = scan_paths(root, [fpath.name])
                rules = {f.rule_id for f in report.findings}
                self.assertIn(expected_rule, rules, f"Expected {expected_rule} for {fpath.name}")
                for finding in report.findings:
                    self.assertNotIn(raw_secret, report.format_finding(finding))

    def test_detects_private_keys_passwords_and_env_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("DB_PASS=supersecret123\n", encoding="utf-8")
            (root / "key.txt").write_text("-----BEGIN RSA PRIVATE KEY-----\n", encoding="utf-8")
            (root / "auth.py").write_text('db_password = "RealLookingPassword!99"\n', encoding="utf-8")

            report = scan_paths(root, [".env", "key.txt", "auth.py"])
            rules = {f.rule_id for f in report.findings}
            self.assertIn("credential-file", rules)
            self.assertIn("private-key-header", rules)
            self.assertIn("generic-secret-assignment", rules)

    def test_detects_credential_temp_and_generated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("FOO=bar\n", encoding="utf-8")
            (root / "notes.tmp").write_text("scratch\n", encoding="utf-8")
            (root / "dist").mkdir()
            (root / "dist" / "bundle.js").write_text("console.log(1)\n", encoding="utf-8")

            report = scan_paths(root, [".env", "notes.tmp", "dist/bundle.js"])
            categories = {f.category for f in report.findings}
            self.assertIn("credential_file", categories)
            self.assertIn("temp_file", categories)
            self.assertIn("generated_file", categories)

    def test_scoped_suppression_and_changed_credential_detection(self) -> None:
        """Exact fixture fingerprints are suppressible, but changing the credential or adding another is detected."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Exact fingerprint inline suppression hides ONLY that credential, NOT an AWS key or a second generic credential on the same line
            same_line = root / "same_line.py"
            same_line.write_text('API_KEY = "suppressed_test_val_123"\n', encoding="utf-8")
            fp_api = scan_paths(root, ["same_line.py"]).findings[0].fingerprint

            same_line.write_text(
                f'API_KEY = "suppressed_test_val_123"; AWS = "AKIA9876543210REALKY"  # git-contrib:ignore={fp_api}\n',
                encoding="utf-8",
            )
            r1 = scan_paths(root, ["same_line.py"])
            self.assertEqual([f.rule_id for f in r1.findings], ["aws-access-key"])
            self.assertEqual(r1.suppressed_count, 1)

            two_generic = root / "two_generic.py"
            two_generic.write_text('API_KEY = "suppressed_test_val_123"\n', encoding="utf-8")
            fp_two = scan_paths(root, ["two_generic.py"]).findings[0].fingerprint
            two_generic.write_text(
                f'API_KEY = "suppressed_test_val_123"; SECRET_KEY = "second_real_secret_456"  # git-contrib:ignore={fp_two}\n',
                encoding="utf-8",
            )
            r_two = scan_paths(root, ["two_generic.py"])
            self.assertEqual([f.rule_id for f in r_two.findings], ["generic-secret-assignment"])
            self.assertEqual(r_two.suppressed_count, 1)

            # 2. Bare git-contrib:ignore without target must NOT suppress anything
            bare = root / "bare.py"
            bare.write_text('API_KEY = "unsuppressed_real_key_123"  # git-contrib:ignore\n', encoding="utf-8")
            r2 = scan_paths(root, ["bare.py"])
            self.assertEqual(len(r2.findings), 1)

            # 3. Exact fingerprint suppression leaves adjacent real credentials flagged
            tests_dir = root / "tests"
            tests_dir.mkdir()
            fixture = tests_dir / "test_fixture.py"
            fixture.write_text('API_KEY = "fixture_synthetic_val_999"\n', encoding="utf-8")
            adjacent = tests_dir / "test_adjacent_real.py"
            adjacent.write_text('TOKEN = "ghp_RealAdjacentSecret9876543210abcdef"\n', encoding="utf-8")

            first = scan_paths(root, ["tests/test_fixture.py"])
            fp = first.findings[0].fingerprint
            (root / ".git-contrib-ignore").write_text(f"fingerprint:{fp}\n", encoding="utf-8")

            combined = scan_paths(root, ["tests/test_fixture.py", "tests/test_adjacent_real.py"])
            self.assertEqual(len(combined.findings), 1)
            self.assertEqual(combined.findings[0].path, "tests/test_adjacent_real.py")
            self.assertEqual(combined.suppressed_count, 1)

            # 4. Changing the credential on the previously suppressed line is immediately detected
            fixture.write_text('API_KEY = "changed_real_credential_888"\n', encoding="utf-8")
            after_change = scan_paths(root, ["tests/test_fixture.py"])
            self.assertEqual(len(after_change.findings), 1)
            self.assertEqual(after_change.findings[0].rule_id, "generic-secret-assignment")


if __name__ == "__main__":
    unittest.main()
