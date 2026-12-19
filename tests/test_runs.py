import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from message_disentaglement_validation.runs import RunEvidenceError, RunRecorder


class RunRecorderTests(unittest.TestCase):
    def test_unique_runs_preserve_terminal_evidence_and_completed_results(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = RunRecorder(
                Path(directory) / "runs", validator_root=Path(directory)
            )
            first = recorder.create(
                "repo", "commit", "full", "default", {"datasets": []}
            )
            second = recorder.create(
                "repo", "commit", "full", "default", {"datasets": []}
            )

            self.assertNotEqual(first.run_id, second.run_id)
            self.assertNotEqual(first.directory, second.directory)
            self.assertEqual(first.read()["status"], "running")
            first.complete(
                {"run_id": first.run_id, "AC1": {"status": "accepted"}}, {"VM1": {}}
            )
            first_result = first.directory / "result.json"
            first_run = first.directory / "run.json"
            result_bytes = first_result.read_bytes()
            run_bytes = first_run.read_bytes()
            second.complete({"run_id": second.run_id}, {})
            third = recorder.create(
                "repo", "commit", "partial", "default", {"datasets": []}
            )
            third.fail("expected failure")

            self.assertEqual(first_result.read_bytes(), result_bytes)
            self.assertEqual(first_run.read_bytes(), run_bytes)
            self.assertEqual(json.loads(result_bytes)["run_id"], first.run_id)
            self.assertEqual(second.read()["status"], "completed")
            self.assertEqual(third.read()["status"], "failed")
            with self.assertRaises(RunEvidenceError):
                first.update(status="running")

    def test_metadata_records_exact_revision_configuration_and_all_uncommitted_changes(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tracked.txt").write_text("before\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "config",
                    "user.email",
                    "test@example.invalid",
                ],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(root), "config", "user.name", "Test"], check=True
            )
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(root), "commit", "-qm", "initial"], check=True
            )
            revision = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()
            (root / "tracked.txt").write_text(
                "after\nclient_secret : diff-client-secret\n", encoding="utf-8"
            )
            (root / "untracked.txt").write_text(
                "new-content\ntoken = diff-token-secret\n", encoding="utf-8"
            )
            configuration = {"datasets": [{"name": "fixture"}], "threshold": 0.8}

            run = RunRecorder(root / "runs", root).create(
                "https://example.invalid/repo",
                "abc123",
                "partial",
                "default",
                configuration,
            )
            metadata = run.read()

            self.assertEqual(metadata["validator"]["revision"], revision)
            self.assertIn("after", metadata["validator"]["uncommitted_diff"])
            self.assertIn("new-content", metadata["validator"]["uncommitted_diff"])
            self.assertNotIn("diff-client-secret", json.dumps(metadata))
            self.assertNotIn("diff-token-secret", json.dumps(metadata))
            self.assertEqual(metadata["solution"]["requested_commit"], "abc123")
            self.assertEqual(metadata["resolved_configuration"], configuration)
            self.assertEqual(metadata["validation_scope"], "partial")
            self.assertEqual(metadata["base_profile"], "default")
            self.assertIn("python", metadata["runtime"])
            self.assertIn("platform", metadata["runtime"])
            self.assertIn("PyYAML", metadata["runtime"]["dependencies"])

    def test_evidence_serialization_rejects_non_finite_floats(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = RunRecorder(root / "runs", root).create(
                "repo", "commit", "full", "default", {"datasets": []}
            )

            with self.assertRaises(ValueError):
                run.write_artifact("invalid.json", {"value": float("nan")})

            self.assertFalse((run.directory / "invalid.json").exists())

    def test_run_evidence_redacts_credentials_in_repositories_configuration_and_errors(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recorder = RunRecorder(root / "runs", root)
            run = recorder.create(
                "https://user:super-secret-token@example.invalid/repo",
                "commit",
                "full",
                "default",
                {"api_key": "abcdef123", "example": "password=qwerty"},
            )
            run.fail("authorization=Bearer top-secret")

            evidence = json.dumps(run.read())
            self.assertNotIn("super-secret-token", evidence)
            self.assertNotIn("abcdef123", evidence)
            self.assertNotIn("qwerty", evidence)
            self.assertNotIn("top-secret", evidence)
            self.assertIn("<redacted>", evidence)


if __name__ == "__main__":
    unittest.main()
