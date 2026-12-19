"""Isolated exact-revision solution execution."""

import json
import os
import re
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path

from .metrics import parse_prediction_jsonl
from .security import redact_text, redact_value


class SolutionRunnerError(RuntimeError):
    """The validator could not prepare or invoke a solution."""


_ENVIRONMENT_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")


def _minimal_environment():
    return {
        name: os.environ[name] for name in _ENVIRONMENT_ALLOWLIST if name in os.environ
    }


def _contains_ground_truth(value):
    if isinstance(value, dict):
        return "source_conversation_id" in value or any(
            _contains_ground_truth(child) for child in value.values()
        )
    if isinstance(value, list):
        return any(_contains_ground_truth(child) for child in value)
    return False


class PythonEnvironmentPreparer:
    """Create an isolated environment only when the checkout declares dependencies."""

    def __call__(self, checkout, python, requirements, environment_directory):
        requirements_path = Path(checkout) / requirements
        if (
            not requirements_path.is_file()
            or not requirements_path.read_text(encoding="utf-8").strip()
        ):
            return python
        subprocess.run(
            [python, "-m", "venv", str(environment_directory)],
            check=True,
            capture_output=True,
            text=True,
            env=_minimal_environment(),
        )
        environment_python = Path(environment_directory) / "bin" / "python"
        subprocess.run(
            [
                str(environment_python),
                "-m",
                "pip",
                "install",
                "-r",
                str(requirements_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            env=_minimal_environment(),
        )
        return str(environment_python)


class SolutionRunner:
    """Clone, verify, prepare, and execute one solution revision."""

    def __init__(self, work_directory, environment_preparer=None, timeout=600):
        self.work_directory = Path(work_directory)
        self.environment_preparer = environment_preparer or PythonEnvironmentPreparer()
        self.timeout = timeout

    def execute(
        self,
        repository,
        commit,
        threads,
        solution_overrides,
        solution_config,
        artifact_directory,
        scenario="normal",
    ):
        if repository not in solution_config.get("allowed_repositories", []):
            raise SolutionRunnerError(
                f"Solution repository is not allowed: {repository}"
            )
        artifacts = Path(artifact_directory)
        artifacts.mkdir(parents=True, exist_ok=True)
        execution_directory = self.work_directory / uuid.uuid4().hex
        execution_directory.mkdir(parents=True, exist_ok=False)
        try:
            return self._execute(
                repository=repository,
                commit=commit,
                threads=threads,
                solution_overrides=solution_overrides,
                solution_config=solution_config,
                artifacts=artifacts,
                execution_directory=execution_directory,
                scenario=scenario,
            )
        finally:
            shutil.rmtree(execution_directory)

    def _execute(
        self,
        repository,
        commit,
        threads,
        solution_overrides,
        solution_config,
        artifacts,
        execution_directory,
        scenario,
    ):
        input_path = execution_directory / "input.jsonl"
        output_path = execution_directory / "predictions.jsonl"
        serialized = "".join(
            json.dumps(thread, ensure_ascii=False) + "\n" for thread in threads
        )
        if _contains_ground_truth(threads):
            raise SolutionRunnerError("Ground-truth labels reached solution execution")
        candidate_input = serialized
        if scenario == "malformed_input":
            candidate_input = "{not valid jsonl\n"
        input_path.write_text(candidate_input, encoding="utf-8")
        (artifacts / "input.jsonl").write_text(
            redact_text(candidate_input), encoding="utf-8"
        )

        checkout = execution_directory / "checkout"
        self._checkout(repository, commit, checkout)
        verified_commit = subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
        ).strip()
        if verified_commit != commit:
            raise SolutionRunnerError(
                f"Solution commit mismatch: requested {commit}, verified {verified_commit}"
            )
        overrides = shlex.split(solution_overrides)
        self._reject_reserved_overrides(overrides)
        if (
            scenario == "unavailable_external_api"
            and solution_config["negative_scenarios"][scenario] == "auto"
            and not self._uses_external_api(checkout, overrides)
        ):
            observation = self._observation(
                [], verified_commit, input_path, output_path, None, "", "", False
            )
            observation.update({"applicable": False, "scenario": scenario})
            return observation
        python = self.environment_preparer(
            checkout,
            solution_config["python"],
            solution_config["requirements"],
            checkout.parent / "environment",
        )
        command = [python, "disentangle.py"]
        if scenario != "invalid_configuration":
            command.append(f"input_jsonl={input_path.resolve()}")
        command.extend([f"output_json={output_path.resolve()}", *overrides])
        environment = _minimal_environment()
        if scenario == "unavailable_external_api":
            environment["VALIDATION_FORCE_EXTERNAL_API_UNAVAILABLE"] = "1"
            for variable in (
                "OPENAI_BASE_URL",
                "ANTHROPIC_BASE_URL",
                "HTTP_PROXY",
                "HTTPS_PROXY",
            ):
                environment[variable] = "http://127.0.0.1:9"
        try:
            completed = subprocess.run(
                command,
                cwd=checkout,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            if output_path.is_file():
                retained_predictions = output_path.read_bytes().decode(
                    "utf-8", errors="replace"
                )
                (artifacts / "predictions.jsonl").write_text(
                    redact_text(retained_predictions), encoding="utf-8"
                )
            (artifacts / "stderr.log").write_text(
                "Execution timed out\n", encoding="utf-8"
            )
            return self._observation(
                command,
                verified_commit,
                input_path,
                output_path,
                None,
                "",
                "Execution timed out",
                False,
                "Execution timed out",
                timed_out=True,
            )
        if output_path.is_file():
            retained_predictions = output_path.read_bytes().decode(
                "utf-8", errors="replace"
            )
            (artifacts / "predictions.jsonl").write_text(
                redact_text(retained_predictions), encoding="utf-8"
            )
        (artifacts / "stdout.log").write_text(
            redact_text(completed.stdout), encoding="utf-8"
        )
        (artifacts / "stderr.log").write_text(
            redact_text(completed.stderr), encoding="utf-8"
        )
        success = completed.returncode == 0 and output_path.is_file()
        error = None
        if completed.returncode != 0:
            error = (
                completed.stderr.strip()
                or completed.stdout.strip()
                or "Solution failed"
            )
        elif not output_path.is_file():
            error = "Solution did not create its declared prediction output"
        return self._observation(
            command,
            verified_commit,
            input_path,
            output_path,
            completed.returncode,
            completed.stdout,
            completed.stderr,
            success,
            error,
        )

    def execute_negative_scenarios(
        self,
        repository,
        commit,
        threads,
        solution_overrides,
        solution_config,
        artifact_directory,
    ):
        observations = {}
        settings = solution_config["negative_scenarios"]
        for scenario in (
            "invalid_configuration",
            "malformed_input",
            "unavailable_external_api",
        ):
            enabled = settings[scenario] is True or (
                scenario == "unavailable_external_api" and settings[scenario] == "auto"
            )
            if not enabled:
                continue
            observation = self.execute(
                repository=repository,
                commit=commit,
                threads=threads,
                solution_overrides=solution_overrides,
                solution_config=solution_config,
                artifact_directory=Path(artifact_directory) / scenario,
                scenario=scenario,
            )
            observation["applicable"] = observation.get("applicable", True)
            observation["scenario"] = scenario
            observations[scenario] = observation
        return observations

    @staticmethod
    def _uses_external_api(checkout, overrides):
        override_text = " ".join(overrides).lower()
        if any(
            token in override_text for token in ("api_base", "base_url", "provider=")
        ):
            return True
        imports = ("openai", "anthropic", "requests", "httpx")
        for path in Path(checkout).rglob("*.py"):
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if any(
                f"import {name}" in source or f"from {name}" in source
                for name in imports
            ):
                return True
        return False

    @staticmethod
    def _checkout(repository, commit, checkout):
        try:
            subprocess.run(
                ["git", "clone", "--quiet", "--no-checkout", repository, str(checkout)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", str(checkout), "checkout", "--quiet", "--detach", commit],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as error:
            raise SolutionRunnerError(
                f"Unable to checkout requested solution revision: {error.stderr.strip()}"
            ) from error

    @staticmethod
    def _reject_reserved_overrides(overrides):
        for override in overrides:
            key = override.split("=", 1)[0].lstrip("+~")
            if key in ("input_jsonl", "output_json"):
                raise SolutionRunnerError(
                    f"Validator-owned argument cannot be overridden: {key}"
                )
            if key.split(".")[-1] == "source_conversation_id" or re.search(
                r"(?<!\w)source_conversation_id\b[\"']?\s*[:=]", override
            ):
                raise SolutionRunnerError(
                    "Ground-truth labels cannot be supplied as solution arguments"
                )

    @staticmethod
    def _observation(
        command,
        verified_commit,
        input_path,
        output_path,
        returncode,
        stdout,
        stderr,
        success,
        error=None,
        timed_out=False,
    ):
        observation = redact_value(
            {
                "success": success,
                "verified_commit": verified_commit,
                "command": [str(value) for value in command],
                "input_path": str(input_path),
                "output_path": str(output_path),
                "output_exists": output_path.is_file(),
                "returncode": returncode,
                "timed_out": timed_out,
                "stdout": stdout,
                "stderr": stderr,
                "error": error,
            }
        )
        parsed = parse_prediction_jsonl(output_path)
        observation["predictions"] = parsed["predictions"]
        observation["prediction_errors"] = parsed["errors"]
        return observation
