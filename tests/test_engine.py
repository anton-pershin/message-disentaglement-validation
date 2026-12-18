import hashlib
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

import yaml
from test_datasets import DATA, CountingGenerator
from test_solution_runner import make_repo

from message_disentaglement_validation.datasets import DatasetCache
from message_disentaglement_validation.engine import (
    ValidationEngine,
    ValidationRunError,
)
from message_disentaglement_validation.profiles import ProfileRegistry
from message_disentaglement_validation.solution_runner import SolutionRunner

ROOT = Path(__file__).resolve().parents[1]


def fixture_configuration(repository=None):
    configuration = ProfileRegistry(ROOT / "config" / "profiles").configuration(
        "default"
    )
    if repository is not None:
        configuration["solution"]["allowed_repositories"] = [str(repository)]
    configuration["datasets"] = [
        {
            "name": "fixture",
            "source": {"name": "fixture-source", "revision": "v1", "split": "train"},
            "generator": {"repository": "fixture-generator", "revision": "v1"},
            "generation": {
                "random_seed": 7,
                "min_turn_count": 1,
                "max_words_per_message": 10,
                "group_size_range": [1, 1],
            },
            "expected_sha256": hashlib.sha256(DATA).hexdigest(),
            "execution_population": {"mode": "all"},
        }
    ]
    configuration["solution"]["python"] = sys.executable
    return configuration


def credential_engine(root, secret):
    repo, revision = make_repo(root)
    configuration = fixture_configuration(repo)
    data = (
        json.dumps(
            {
                "messages": [
                    {
                        "text": f"api_key={secret} remains aligned",
                        "person_id": "p0",
                        "source_conversation_id": "c0",
                    }
                ]
            },
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    configuration["datasets"][0]["expected_sha256"] = hashlib.sha256(data).hexdigest()
    profiles = root / "profiles"
    profiles.mkdir()
    (profiles / "default.yaml").write_text(
        yaml.safe_dump(configuration, sort_keys=False), encoding="utf-8"
    )
    engine = ValidationEngine(
        root,
        profile_registry=ProfileRegistry(profiles),
        dataset_cache=DatasetCache(
            root / "cache", generator=CountingGenerator(data=data)
        ),
    )
    return engine, repo, revision


def assert_raw_work_removed_and_evidence_redacted(test, root, run_directory, secret):
    work = root / ".validation-work"
    test.assertTrue(work.is_dir())
    test.assertEqual(list(work.iterdir()), [])
    retained_input = run_directory / "datasets" / "00_fixture" / "input.jsonl"
    retained_predictions = (
        run_directory / "datasets" / "00_fixture" / "predictions.jsonl"
    )
    test.assertTrue(retained_input.is_file())
    test.assertTrue(retained_predictions.is_file())
    for path in run_directory.rglob("*"):
        if path.is_file():
            test.assertNotIn(
                secret,
                path.read_bytes().decode("utf-8", errors="replace"),
                str(path),
            )
    test.assertIn("<redacted>", retained_input.read_text(encoding="utf-8"))
    test.assertIn("<redacted>", retained_predictions.read_text(encoding="utf-8"))


class ValidationEngineTests(unittest.TestCase):
    def test_full_validation_runs_fixture_end_to_end_and_persists_all_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(fixture_configuration(repo), sort_keys=False),
                encoding="utf-8",
            )
            generator = CountingGenerator()
            engine = ValidationEngine(
                root,
                profile_registry=ProfileRegistry(profiles),
                dataset_cache=DatasetCache(root / "cache", generator=generator),
                solution_runner=SolutionRunner(
                    root / "work", environment_preparer=lambda *args: sys.executable
                ),
            )

            response = engine.validate(str(repo), revision)

            self.assertEqual(response["validation_scope"], "full")
            self.assertEqual(response["profile"], "default")
            self.assertTrue(
                all(
                    response[f"AC{index}"]["status"] != "invalid"
                    for index in range(1, 7)
                ),
                response,
            )
            run_directory = Path(response["artifacts_location"])
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["solution"]["verified_commit"], revision)
            self.assertEqual(
                run["resolved_configuration"]["datasets"][0]["name"], "fixture"
            )
            self.assertEqual(
                json.loads((run_directory / "result.json").read_text(encoding="utf-8")),
                response,
            )
            self.assertTrue((run_directory / "metrics.json").is_file())
            self.assertTrue((run_directory / "evaluation.json").is_file())
            prediction_files = list(run_directory.glob("datasets/*/predictions.jsonl"))
            self.assertEqual(len(prediction_files), 1)
            input_file = next(run_directory.glob("datasets/*/input.jsonl"))
            self.assertNotIn(
                "source_conversation_id", input_file.read_text(encoding="utf-8")
            )
            self.assertEqual(len(generator.calls), 1)

    def test_completed_run_removes_raw_credential_work_and_keeps_redacted_evidence(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = "completed-run-credential-canary"
            engine, repo, revision = credential_engine(root, secret)

            response = engine.validate(str(repo), revision)

            run_directory = Path(response["artifacts_location"])
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "completed")
            assert_raw_work_removed_and_evidence_redacted(
                self, root, run_directory, secret
            )

    def test_failed_run_removes_raw_credential_work_and_keeps_redacted_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = "failed-run-credential-canary"
            engine, repo, revision = credential_engine(root, secret)

            with mock.patch(
                "message_disentaglement_validation.engine.compute_metrics",
                side_effect=RuntimeError("metric infrastructure failed"),
            ):
                with self.assertRaises(ValidationRunError) as caught:
                    engine.validate(str(repo), revision)

            run_directory = Path(caught.exception.artifacts_location)
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "failed")
            self.assertIn("metric infrastructure failed", run["error"])
            assert_raw_work_removed_and_evidence_redacted(
                self, root, run_directory, secret
            )

    def test_partial_validation_retains_modified_copy_and_never_changes_registered_profile(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            registered = fixture_configuration(repo)
            profiles = root / "profiles"
            profiles.mkdir()
            profile_path = profiles / "default.yaml"
            profile_path.write_text(
                yaml.safe_dump(registered, sort_keys=False), encoding="utf-8"
            )
            engine = ValidationEngine(
                root,
                profile_registry=ProfileRegistry(profiles),
                dataset_cache=DatasetCache(
                    root / "cache", generator=CountingGenerator()
                ),
                solution_runner=SolutionRunner(
                    root / "work", environment_preparer=lambda *args: sys.executable
                ),
            )
            modified = deepcopy(registered)
            modified["datasets"][0]["execution_population"] = {
                "mode": "first_n",
                "thread_count": 1,
            }
            modified["acceptance_criteria"]["AC4"]["threshold"] = 0.25
            modified["acceptance_criteria"]["AC6"]["in_scope"] = False

            response = engine.validate_partial(str(repo), revision, modified)

            self.assertEqual(response["validation_scope"], "partial")
            self.assertNotIn("AC6", response)
            self.assertEqual(
                response["AC4"]["metrics_status"]["VM8"]["expected_value_or_threshold"],
                0.25,
            )
            run = json.loads(
                (Path(response["artifacts_location"]) / "run.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(run["base_profile"], "default")
            self.assertEqual(run["resolved_configuration"], modified)
            self.assertEqual(
                yaml.safe_load(profile_path.read_text(encoding="utf-8")), registered
            )

    def test_schema_invalid_prediction_completes_with_invalid_criteria(self):
        class InvalidPredictionRunner:
            def execute(
                self,
                repository,
                commit,
                threads,
                solution_overrides,
                solution_config,
                artifact_directory,
            ):
                artifact_directory.mkdir(parents=True, exist_ok=True)
                output_path = artifact_directory / "predictions.jsonl"
                output_path.write_text('{"messages":[null]}\n', encoding="utf-8")
                return {
                    "success": True,
                    "output_exists": True,
                    "verified_commit": commit,
                    "output_path": str(output_path),
                }

            def execute_negative_scenarios(self, **kwargs):
                return {}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(fixture_configuration(), sort_keys=False),
                encoding="utf-8",
            )
            engine = ValidationEngine(
                root,
                profile_registry=ProfileRegistry(profiles),
                dataset_cache=DatasetCache(
                    root / "cache", generator=CountingGenerator()
                ),
                solution_runner=InvalidPredictionRunner(),
            )

            response = engine.validate("unused-repo", "unused-commit")

            self.assertEqual(response["AC1"]["status"], "invalid")
            self.assertEqual(response["AC2"]["status"], "invalid")
            run_directory = Path(response["artifacts_location"])
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            metrics = json.loads(
                (run_directory / "metrics.json").read_text(encoding="utf-8")
            )
            self.assertEqual(run["status"], "completed")
            self.assertFalse(metrics["VM1"]["computed_value"])
            self.assertFalse(metrics["VM4"]["computed_value"])
            for name in ("VM6", "VM7", "VM8", "VM9"):
                self.assertEqual(
                    metrics[name]["computation_status"], "failed_to_compute"
                )

    def test_post_creation_failure_marks_run_failed_and_returns_same_evidence_identity(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(fixture_configuration(), sort_keys=False),
                encoding="utf-8",
            )

            def broken_generator(recipe, destination):
                raise RuntimeError("generator infrastructure unavailable")

            engine = ValidationEngine(
                root,
                profile_registry=ProfileRegistry(profiles),
                dataset_cache=DatasetCache(root / "cache", generator=broken_generator),
            )

            with self.assertRaises(ValidationRunError) as caught:
                engine.validate("unused-repo", "unused-commit")

            run_directory = Path(caught.exception.artifacts_location)
            self.assertEqual(caught.exception.run_id, run_directory.name)
            self.assertIn(caught.exception.run_id, str(caught.exception))
            self.assertIn(str(run_directory), str(caught.exception))
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "failed")
            self.assertIn("generator infrastructure unavailable", run["error"])
            self.assertFalse((run_directory / "result.json").exists())

    def test_interruption_marks_run_aborted_without_overwriting_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(fixture_configuration(), sort_keys=False),
                encoding="utf-8",
            )

            def interrupted_generator(recipe, destination):
                raise KeyboardInterrupt()

            engine = ValidationEngine(
                root,
                profile_registry=ProfileRegistry(profiles),
                dataset_cache=DatasetCache(
                    root / "cache", generator=interrupted_generator
                ),
            )
            with self.assertRaises(KeyboardInterrupt):
                engine.validate("unused-repo", "unused-commit")

            run_directory = next((root / "runs").iterdir())
            run = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "aborted")
            self.assertFalse((run_directory / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
