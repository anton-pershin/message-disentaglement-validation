import json
import logging
import os
import subprocess
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

import yaml
from test_datasets import CountingGenerator
from test_engine import fixture_configuration
from test_solution_runner import make_repo

from message_disentaglement_validation.datasets import DatasetCache
from message_disentaglement_validation.entrypoints import write_response
from message_disentaglement_validation.http_service import make_server, service_cli

ROOT = Path(__file__).resolve().parents[1]


class CommandLineInterfaceTests(unittest.TestCase):
    def test_full_cli_executes_registered_profile_and_writes_complete_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            configuration = fixture_configuration(repo)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(configuration, sort_keys=False), encoding="utf-8"
            )
            DatasetCache(root / "cache", generator=CountingGenerator()).load(
                configuration["datasets"][0]
            )
            output = root / "response.json"
            environment = os.environ.copy()
            environment.update(
                {
                    "VALIDATION_PROFILES_PATH": str(profiles),
                    "VALIDATION_CACHE_ROOT": str(root / "cache"),
                    "VALIDATION_WORK_ROOT": str(root / "work"),
                    "VALIDATION_RUNS_ROOT": str(root / "runs"),
                }
            )

            completed = subprocess.run(
                [
                    "/usr/bin/python3",
                    "validation_cli.py",
                    f"repo={repo}",
                    f"commit={revision}",
                    f"output_json={output}",
                ],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            response = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(response["validation_scope"], "full")
            self.assertEqual(response["profile"], "default")
            self.assertTrue(
                (Path(response["artifacts_location"]) / "result.json").is_file()
            )

    def test_partial_cli_requires_and_uses_complete_modified_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, revision = make_repo(root)
            configuration = fixture_configuration(repo)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "default.yaml").write_text(
                yaml.safe_dump(configuration, sort_keys=False), encoding="utf-8"
            )
            DatasetCache(root / "cache", generator=CountingGenerator()).load(
                configuration["datasets"][0]
            )
            configuration["datasets"][0]["execution_population"] = {
                "mode": "first_n",
                "thread_count": 1,
            }
            configuration["acceptance_criteria"]["AC6"]["in_scope"] = False
            partial = root / "partial.yaml"
            partial.write_text(
                yaml.safe_dump(configuration, sort_keys=False), encoding="utf-8"
            )
            output = root / "partial-response.json"
            environment = os.environ.copy()
            environment.update(
                {
                    "VALIDATION_PROFILES_PATH": str(profiles),
                    "VALIDATION_CACHE_ROOT": str(root / "cache"),
                    "VALIDATION_WORK_ROOT": str(root / "work"),
                    "VALIDATION_RUNS_ROOT": str(root / "runs"),
                }
            )

            completed = subprocess.run(
                [
                    "/usr/bin/python3",
                    "validation_cli_partial.py",
                    f"repo={repo}",
                    f"commit={revision}",
                    f"output_json={output}",
                    f"partial_config={partial}",
                ],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            response = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(response["validation_scope"], "partial")
            self.assertNotIn("AC6", response)

    def test_cli_response_serialization_rejects_non_finite_floats(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "response.json"

            with self.assertRaises(ValueError):
                write_response(output, {"run_id": "run", "value": float("inf")})

    def test_cli_rejects_malformed_requests_with_nonzero_status_and_no_output(self):
        completed = subprocess.run(
            ["/usr/bin/python3", "validation_cli.py", "repo=only"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Missing arguments", completed.stderr)


class ServiceConfigurationTests(unittest.TestCase):
    def test_http_service_binds_to_loopback_by_default(self):
        engine = mock.MagicMock()
        server = mock.MagicMock()
        with (
            mock.patch(
                "message_disentaglement_validation.entrypoints.build_engine",
                return_value=engine,
            ),
            mock.patch(
                "message_disentaglement_validation.http_service.make_server",
                return_value=server,
            ) as make,
        ):
            status = service_cli([])

        self.assertEqual(status, 0)
        make.assert_called_once_with(engine, "127.0.0.1", 8000, "default")
        server.serve_forever.assert_called_once_with()
        server.server_close.assert_called_once_with()


class FakeHTTPValidationEngine:
    def __init__(self):
        self.calls = []

    def configuration_response(self, profile):
        self.calls.append(("configuration", profile))
        return {
            "profile": profile,
            "schema": {"type": "object"},
            "configuration": {"datasets": []},
        }

    def validate(self, repository, commit, solution_overrides="", profile="default"):
        self.calls.append(("full", repository, commit, solution_overrides, profile))
        return {
            "run_id": "full-run",
            "artifacts_location": "/runs/full-run",
            "profile": profile,
            "validation_scope": "full",
            "AC1": {"status": "accepted", "metrics_status": {}},
        }

    def validate_partial(
        self,
        repository,
        commit,
        configuration,
        solution_overrides="",
        profile="default",
    ):
        self.calls.append(
            ("partial", repository, commit, configuration, solution_overrides, profile)
        )
        return {
            "run_id": "partial-run",
            "artifacts_location": "/runs/partial-run",
            "profile": profile,
            "validation_scope": "partial",
        }


class HTTPInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeHTTPValidationEngine()
        self.server = make_server(self.engine, "127.0.0.1", 0, "default")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = (
            None
            if body is None
            else (body if isinstance(body, str) else json.dumps(body))
        )
        connection.request(
            method,
            path,
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        result = json.loads(response.read().decode("utf-8"))
        status = response.status
        connection.close()
        return status, result

    def test_configuration_full_and_partial_endpoints_delegate_and_return_identity(
        self,
    ):
        status, configuration = self.request("GET", "/profiles/default/configuration")
        self.assertEqual(status, 200)
        self.assertEqual(configuration["profile"], "default")
        self.assertIn("schema", configuration)
        self.assertIn("configuration", configuration)

        status, full = self.request(
            "POST",
            "/validate",
            {"repo": "repo", "commit": "abc", "solution_overrides": "x=1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(full["validation_scope"], "full")
        self.assertEqual(full["run_id"], "full-run")
        self.assertIn(("full", "repo", "abc", "x=1", "default"), self.engine.calls)

        modified = {"datasets": [], "complete": True}
        status, partial = self.request(
            "POST",
            "/validate_partial",
            {"repo": "repo", "commit": "def", "configuration": modified},
        )
        self.assertEqual(status, 200)
        self.assertEqual(partial["validation_scope"], "partial")
        self.assertIn(
            ("partial", "repo", "def", modified, "", "default"), self.engine.calls
        )

    def test_malformed_http_requests_return_client_errors_without_validation_runs(self):
        requests = [
            ("POST", "/validate", "{"),
            ("POST", "/validate", {"repo": "repo"}),
            ("POST", "/validate", {"repo": "repo", "commit": "abc", "unknown": 1}),
            ("POST", "/validate_partial", {"repo": "repo", "commit": "abc"}),
        ]
        initial_calls = list(self.engine.calls)
        for method, path, body in requests:
            with self.subTest(path=path, body=body):
                status, response = self.request(method, path, body)
                self.assertEqual(status, 400)
                self.assertIn("error", response)
        status, _ = self.request("GET", "/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(self.engine.calls, initial_calls)

    def test_http_rejects_non_finite_json_constants_without_validation(self):
        initial_calls = list(self.engine.calls)
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                body = (
                    '{"repo":"repo","commit":"abc","configuration":'
                    f'{{"datasets":[],"threshold":{constant}}}}}'
                )

                status, response = self.request("POST", "/validate_partial", body)

                self.assertEqual(status, 400)
                self.assertIn("finite", response["error"])
        self.assertEqual(self.engine.calls, initial_calls)

    def test_http_rejects_json_floats_that_overflow_to_infinity(self):
        initial_calls = list(self.engine.calls)
        for number in ("1e999", "-1e999"):
            with self.subTest(number=number):
                body = (
                    '{"repo":"repo","commit":"abc","configuration":'
                    f'{{"datasets":[],"threshold":{number}}}}}'
                )

                status, response = self.request("POST", "/validate_partial", body)

                self.assertEqual(status, 400)
                self.assertIn("finite", response["error"])
        self.assertEqual(self.engine.calls, initial_calls)

    def test_http_response_serialization_rejects_non_finite_floats(self):
        with mock.patch.object(
            self.engine, "validate", return_value={"computed_value": float("nan")}
        ):
            status, response = self.request(
                "POST", "/validate", {"repo": "repo", "commit": "abc"}
            )

        self.assertEqual(status, 400)
        self.assertIn("error", response)

    def test_unexpected_exception_logs_redact_credentials_and_tracebacks(self):
        logger_name = "message_disentaglement_validation.http_service"
        cases = (
            (
                "parser",
                "validate",
                ("POST", "/validate", {"repo": "repo", "commit": "abc"}),
            ),
            (
                "infrastructure",
                "configuration_response",
                ("GET", "/profiles/default/configuration", None),
            ),
        )
        for label, method_name, request in cases:
            with self.subTest(label=label):
                secret = f"{label}-credential-value"
                error = RuntimeError(f"{label} failed with api_key={secret}")
                with mock.patch.object(self.engine, method_name, side_effect=error):
                    with self.assertLogs(logger_name, level="ERROR") as captured:
                        status, response = self.request(*request)
                emitted = "\n".join(
                    logging.Formatter().format(record) for record in captured.records
                )
                self.assertEqual(status, 500)
                self.assertNotIn(secret, emitted)
                self.assertNotIn(secret, json.dumps(response))
                self.assertIn("<redacted>", emitted)


if __name__ == "__main__":
    unittest.main()
