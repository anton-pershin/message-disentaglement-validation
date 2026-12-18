import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from message_disentaglement_validation.solution_runner import (
    PythonEnvironmentPreparer,
    SolutionRunner,
    SolutionRunnerError,
)

SCRIPT = """import json, os, pathlib, sys
args = dict(value.split('=', 1) for value in sys.argv[1:])
if os.environ.get('VALIDATION_FORCE_EXTERNAL_API_UNAVAILABLE'):
    raise SystemExit('external inference API unavailable')
if not args.get('input_jsonl') or not args.get('output_json'):
    raise SystemExit('input_jsonl and output_json are required')
rows = [json.loads(line) for line in pathlib.Path(args['input_jsonl']).read_text(encoding='utf-8').splitlines()]
for row in rows:
    for message in row['messages']:
        message['predicted_conversation_id'] = 'conversation_0'
path = pathlib.Path(args['output_json'])
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(''.join(json.dumps(row) + '\\n' for row in rows), encoding='utf-8')
print(path)
"""


def make_repo(root):
    repo = root / "solution"
    repo.mkdir()
    (repo / "disentangle.py").write_text(SCRIPT, encoding="utf-8")
    (repo / "requirements.txt").write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "first"], check=True)
    revision = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    return repo, revision


def solution_config(repo, negative_scenarios=None):
    configuration = {
        "python": "python3",
        "requirements": "requirements.txt",
        "allowed_repositories": [str(repo)],
    }
    if negative_scenarios is not None:
        configuration["negative_scenarios"] = negative_scenarios
    return configuration


class SolutionRunnerTests(unittest.TestCase):
    def test_rejects_untrusted_repository_before_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            configuration = solution_config(
                "https://github.com/anton-pershin/message-disentaglement"
            )
            with (
                mock.patch.object(SolutionRunner, "_checkout") as checkout,
                mock.patch(
                    "message_disentaglement_validation.solution_runner.subprocess.check_output",
                    return_value="abc\n",
                ),
                mock.patch(
                    "message_disentaglement_validation.solution_runner.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 1, "", "failure"),
                ),
            ):
                with self.assertRaisesRegex(SolutionRunnerError, "not allowed"):
                    runner.execute(
                        repository="https://example.invalid/untrusted.git",
                        commit="abc",
                        threads=[],
                        solution_overrides="",
                        solution_config=configuration,
                        artifact_directory=root / "artifacts",
                    )
                checkout.assert_not_called()

    def test_executes_exact_commit_with_prepared_environment_and_reserved_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            (repo / "disentangle.py").write_text(
                "raise SystemExit('wrong revision')\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "second"], check=True
            )
            prepare_calls = []

            def prepare(checkout, python, requirements, environment_directory):
                prepare_calls.append(
                    (checkout, python, requirements, environment_directory)
                )
                return sys.executable

            runner = SolutionRunner(root / "work", environment_preparer=prepare)
            artifacts = root / "artifacts"
            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[{"messages": [{"text": "hello", "person_id": "p0"}]}],
                solution_overrides="method=test",
                solution_config=solution_config(repo),
                artifact_directory=artifacts,
            )

            self.assertTrue(result["success"], result)
            self.assertEqual(result["verified_commit"], revision)
            self.assertEqual(result["returncode"], 0)
            self.assertEqual(len(prepare_calls), 1)
            self.assertIn("method=test", result["command"])
            prediction = result["predictions"][0]
            self.assertEqual(
                prediction["messages"][0]["predicted_conversation_id"], "conversation_0"
            )
            self.assertFalse(Path(result["input_path"]).exists())
            self.assertNotIn(
                "source_conversation_id",
                (artifacts / "input.jsonl").read_text(encoding="utf-8"),
            )

    def test_rejects_solution_overrides_of_validator_owned_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            with self.assertRaises(SolutionRunnerError):
                runner.execute(
                    repository=str(repo),
                    commit=revision,
                    threads=[],
                    solution_overrides="output_json=/tmp/stolen",
                    solution_config=solution_config(repo),
                    artifact_directory=root / "artifacts",
                )

    def test_rejects_deletion_of_validator_owned_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            for override in ("~input_jsonl", "~output_json"):
                with (
                    self.subTest(override=override),
                    self.assertRaises(SolutionRunnerError),
                ):
                    runner.execute(
                        repository=str(repo),
                        commit=revision,
                        threads=[],
                        solution_overrides=override,
                        solution_config=solution_config(repo),
                        artifact_directory=root / "artifacts",
                    )

    def test_checkout_failure_removes_work_directory_and_keeps_redacted_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, _ = make_repo(root)
            work = root / "work"
            artifacts = root / "artifacts"
            secret = "checkout-input-credential"
            runner = SolutionRunner(
                work, environment_preparer=lambda *args: sys.executable
            )

            with self.assertRaises(SolutionRunnerError):
                runner.execute(
                    repository=str(repo),
                    commit="0" * 40,
                    threads=[
                        {"messages": [{"text": f"api_key={secret}", "person_id": "p0"}]}
                    ],
                    solution_overrides="",
                    solution_config=solution_config(repo),
                    artifact_directory=artifacts,
                )

            self.assertEqual(list(work.iterdir()), [])
            retained_input = (artifacts / "input.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(secret, retained_input)
            self.assertIn("<redacted>", retained_input)

    def test_prediction_parser_errors_are_returned_after_work_directory_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, _ = make_repo(root)
            (repo / "disentangle.py").write_text(
                (repo / "disentangle.py").read_text(encoding="utf-8")
                + "path.write_text('{not valid jsonl\\n', encoding='utf-8')\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "invalid predictions"],
                check=True,
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            work = root / "work"
            runner = SolutionRunner(
                work, environment_preparer=lambda *args: sys.executable
            )

            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides="",
                solution_config=solution_config(repo),
                artifact_directory=root / "artifacts",
            )

            self.assertTrue(result["prediction_errors"])
            self.assertEqual(result["predictions"], [])
            self.assertEqual(list(work.iterdir()), [])

    def test_negative_scenarios_return_descriptive_unsuccessful_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            observations = runner.execute_negative_scenarios(
                repository=str(repo),
                commit=revision,
                threads=[{"messages": [{"text": "hello", "person_id": "p0"}]}],
                solution_overrides="",
                solution_config=solution_config(
                    repo,
                    {
                        "invalid_configuration": True,
                        "malformed_input": True,
                        "unavailable_external_api": False,
                    },
                ),
                artifact_directory=root / "negative",
            )

            self.assertEqual(
                set(observations), {"invalid_configuration", "malformed_input"}
            )
            for observation in observations.values():
                self.assertTrue(observation["applicable"])
                self.assertFalse(observation["success"])
                self.assertFalse(observation["output_exists"])
                self.assertFalse(observation["timed_out"])
                self.assertNotIn(observation["returncode"], (None, 0))
                self.assertTrue(observation["error"])
            self.assertEqual(list((root / "work").iterdir()), [])

    def test_unavailable_external_api_scenario_uses_failure_test_double(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            observations = runner.execute_negative_scenarios(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides="",
                solution_config=solution_config(
                    repo,
                    {
                        "invalid_configuration": False,
                        "malformed_input": False,
                        "unavailable_external_api": True,
                    },
                ),
                artifact_directory=root / "negative",
            )

            observation = observations["unavailable_external_api"]
            self.assertFalse(observation["success"])
            self.assertIn("external inference API unavailable", observation["error"])
            self.assertFalse(observation["output_exists"])

    def test_auto_external_api_scenario_applies_to_api_based_solution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, _ = make_repo(root)
            (repo / "disentangle.py").write_text(
                "import requests\n"
                + (repo / "disentangle.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "external api"], check=True
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            observations = runner.execute_negative_scenarios(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides="",
                solution_config=solution_config(
                    repo,
                    {
                        "invalid_configuration": False,
                        "malformed_input": False,
                        "unavailable_external_api": "auto",
                    },
                ),
                artifact_directory=root / "negative",
            )

            self.assertIn("unavailable_external_api", observations)
            self.assertFalse(observations["unavailable_external_api"]["success"])

    def test_solution_logs_and_command_evidence_redact_secret_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            (repo / "disentangle.py").write_text(
                (repo / "disentangle.py").read_text(encoding="utf-8")
                + "print('api_key=' + args.get('api_key', ''))\n"
                + "print('client_secret : ' + args.get('client_secret', ''))\n"
                + "print('password = ' + args.get('password', ''))\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "log override"], check=True
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )

            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides=(
                    "api_key=super-secret-value "
                    "client_secret=super-client-secret password=super-password-secret"
                ),
                solution_config=solution_config(repo),
                artifact_directory=root / "artifacts",
            )

            self.assertTrue(result["success"])
            for secret in (
                "super-secret-value",
                "super-client-secret",
                "super-password-secret",
            ):
                self.assertNotIn(secret, json.dumps(result))
                self.assertNotIn(
                    secret,
                    (root / "artifacts" / "stdout.log").read_text(encoding="utf-8"),
                )

    def test_raw_working_jsonl_is_removed_while_retained_copies_are_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            work = root / "work"
            concurrent = work / "other-active-execution"
            concurrent.mkdir(parents=True)
            concurrent_input = concurrent / "input.jsonl"
            concurrent_input.write_text("other run\n", encoding="utf-8")
            runner = SolutionRunner(
                work, environment_preparer=lambda *args: sys.executable
            )
            secret = "raw-message-credential"
            text = f"api_key={secret} remains aligned"
            artifacts = root / "artifacts"

            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[{"messages": [{"text": text, "person_id": "p0"}]}],
                solution_overrides="",
                solution_config=solution_config(repo),
                artifact_directory=artifacts,
            )

            self.assertTrue(result["success"], result)
            raw_input = Path(result["input_path"])
            raw_output = Path(result["output_path"])
            self.assertFalse(raw_input.is_relative_to(artifacts))
            self.assertFalse(raw_output.is_relative_to(artifacts))
            self.assertFalse(raw_input.exists())
            self.assertFalse(raw_output.exists())
            self.assertFalse(raw_input.parent.exists())
            prediction = result["predictions"][0]
            self.assertEqual(prediction["messages"][0]["text"], text)
            for retained_path in (
                artifacts / "input.jsonl",
                artifacts / "predictions.jsonl",
            ):
                retained = retained_path.read_text(encoding="utf-8")
                self.assertNotIn(secret, retained)
                self.assertIn("<redacted>", retained)
            self.assertEqual(
                concurrent_input.read_text(encoding="utf-8"), "other run\n"
            )

    def test_message_text_may_mention_label_field_without_being_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[
                    {
                        "messages": [
                            {
                                "text": "source_conversation_id is discussed",
                                "person_id": "p0",
                            }
                        ]
                    }
                ],
                solution_overrides="",
                solution_config=solution_config(repo),
                artifact_directory=root / "artifacts",
            )
            self.assertTrue(result["success"])

    def test_ground_truth_labels_are_rejected_in_threads_and_solution_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            with self.assertRaises(SolutionRunnerError):
                runner.execute(
                    repository=str(repo),
                    commit=revision,
                    threads=[
                        {
                            "messages": [
                                {
                                    "text": "x",
                                    "person_id": "p",
                                    "source_conversation_id": "secret",
                                }
                            ]
                        }
                    ],
                    solution_overrides="",
                    solution_config=solution_config(repo),
                    artifact_directory=root / "labels",
                )
            with self.assertRaises(SolutionRunnerError):
                runner.execute(
                    repository=str(repo),
                    commit=revision,
                    threads=[],
                    solution_overrides="source_conversation_id=secret",
                    solution_config=solution_config(repo),
                    artifact_directory=root / "arguments",
                )

    def test_rejects_ground_truth_labels_in_nested_hydra_overrides(self):
        for override in (
            "method={source_conversation_id:ground-truth}",
            "method={nested:{source_conversation_id:ground-truth}}",
            "method=[{source_conversation_id:ground-truth}]",
        ):
            with self.subTest(override=override):
                with self.assertRaisesRegex(SolutionRunnerError, "Ground-truth labels"):
                    SolutionRunner._reject_reserved_overrides([override])

    def test_candidate_inherits_only_minimal_non_secret_system_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            (repo / "disentangle.py").write_text(
                "import json, os\nprint(json.dumps(dict(os.environ)))\n" + SCRIPT,
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "report environment"],
                check=True,
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            inherited = {
                "OPENAI_API_KEY": "api-secret",
                "CLIENT_SECRET": "client-secret",
                "PASSWORD": "password-secret",
                "VALIDATION_RUNS_ROOT": "/sensitive/runs",
                "XDG_CACHE_HOME": "/sensitive/cache",
                "CUSTOM_NON_SECRET": "not inherited",
            }
            with mock.patch.dict(os.environ, inherited):
                result = runner.execute(
                    repository=str(repo),
                    commit=revision,
                    threads=[],
                    solution_overrides="",
                    solution_config=solution_config(repo),
                    artifact_directory=root / "artifacts",
                )

            candidate_environment = json.loads(result["stdout"].splitlines()[0])
            self.assertLessEqual(
                set(candidate_environment), {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ"}
            )
            self.assertEqual(candidate_environment.get("PATH"), os.environ.get("PATH"))

    def test_dependency_preparation_uses_the_same_minimal_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text(
                "example-dependency==1.0\n", encoding="utf-8"
            )
            inherited = {
                "OPENAI_API_KEY": "api-secret",
                "VALIDATION_CACHE_ROOT": "/sensitive/cache",
                "CUSTOM_NON_SECRET": "not inherited",
            }
            with (
                mock.patch.dict(os.environ, inherited),
                mock.patch(
                    "message_disentaglement_validation.solution_runner.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, "", ""),
                ) as run,
            ):
                PythonEnvironmentPreparer()(
                    root, "python3", "requirements.txt", root / "environment"
                )

            self.assertEqual(run.call_count, 2)
            for call in run.call_args_list:
                self.assertIn("env", call.kwargs)
                environment = call.kwargs.get("env", {})
                self.assertLessEqual(
                    set(environment), {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ"}
                )
                self.assertNotIn("OPENAI_API_KEY", environment)

    def test_timeout_returns_structured_descriptive_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            (repo / "disentangle.py").write_text(
                "import time\ntime.sleep(5)\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "slow"], check=True
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            runner = SolutionRunner(
                root / "work",
                environment_preparer=lambda *args: sys.executable,
                timeout=0.05,
            )
            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides="",
                solution_config=solution_config(repo),
                artifact_directory=root / "artifacts",
            )
            self.assertFalse(result["success"])
            self.assertTrue(result.get("timed_out"))
            self.assertIsNone(result["returncode"])
            self.assertIn("timed out", result["error"])

    def test_timeout_retains_redacted_predictions_and_removes_raw_working_files(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            (repo / "disentangle.py").write_text(
                (repo / "disentangle.py").read_text(encoding="utf-8")
                + "import time\ntime.sleep(5)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "partial output"],
                check=True,
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            runner = SolutionRunner(
                root / "work",
                environment_preparer=lambda *args: sys.executable,
                timeout=0.05,
            )
            secret = "partial-prediction-credential"
            text = f"client_secret={secret} remains aligned"
            artifacts = root / "artifacts"

            result = runner.execute(
                repository=str(repo),
                commit=revision,
                threads=[{"messages": [{"text": text, "person_id": "p0"}]}],
                solution_overrides="",
                solution_config=solution_config(repo),
                artifact_directory=artifacts,
            )

            self.assertTrue(result["timed_out"])
            self.assertTrue(result["output_exists"])
            raw_output = Path(result["output_path"])
            self.assertFalse(raw_output.is_relative_to(artifacts))
            self.assertFalse(raw_output.exists())
            self.assertFalse(raw_output.parent.exists())
            self.assertEqual(
                result["predictions"][0]["messages"][0]["text"],
                text,
            )
            retained_predictions = artifacts / "predictions.jsonl"
            self.assertTrue(retained_predictions.is_file())
            for retained_path in (artifacts / "input.jsonl", retained_predictions):
                retained = retained_path.read_text(encoding="utf-8")
                self.assertNotIn(secret, retained)
                self.assertIn("<redacted>", retained)

    def test_disabled_negative_scenarios_produce_no_applicable_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            runner = SolutionRunner(
                root / "work", environment_preparer=lambda *args: sys.executable
            )
            observations = runner.execute_negative_scenarios(
                repository=str(repo),
                commit=revision,
                threads=[],
                solution_overrides="",
                solution_config=solution_config(
                    repo,
                    {
                        "invalid_configuration": False,
                        "malformed_input": False,
                        "unavailable_external_api": False,
                    },
                ),
                artifact_directory=root / "negative",
            )
            self.assertEqual(observations, {})


if __name__ == "__main__":
    unittest.main()
