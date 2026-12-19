"""Shared full and partial validation orchestration."""

import re
from pathlib import Path

from .datasets import DatasetCache, select_population, separate_labels
from .metrics import build_response, compute_metrics, parse_prediction_jsonl
from .profiles import ProfileRegistry
from .runs import RunRecorder
from .security import redact_text
from .solution_runner import SolutionRunner


class ValidationRunError(RuntimeError):
    """A failure after run creation, with stable evidence identifiers."""

    def __init__(self, message, run_id, artifacts_location):
        super().__init__(message)
        self.run_id = run_id
        self.artifacts_location = artifacts_location


class ValidationEngine:
    """Coordinate profile, dataset, execution, evaluation, and evidence filters."""

    def __init__(
        self,
        root,
        profile_registry=None,
        dataset_cache=None,
        solution_runner=None,
        run_recorder=None,
    ):
        self.root = Path(root)
        self.profiles = profile_registry or ProfileRegistry(
            self.root / "config" / "profiles"
        )
        self.dataset_cache = dataset_cache or DatasetCache(
            self.root / ".cache" / "datasets"
        )
        self.solution_runner = solution_runner or SolutionRunner(
            self.root / ".validation-work"
        )
        self.runs = run_recorder or RunRecorder(self.root / "runs", self.root)

    def configuration_response(self, profile):
        return {
            "profile": profile,
            "schema": self.profiles.schema(profile),
            "configuration": self.profiles.configuration(profile),
        }

    def validate(self, repository, commit, solution_overrides="", profile="default"):
        configuration = self.profiles.configuration(profile)
        return self._execute(
            repository, commit, solution_overrides, profile, "full", configuration
        )

    def validate_partial(
        self,
        repository,
        commit,
        configuration,
        solution_overrides="",
        profile="default",
    ):
        resolved = self.profiles.resolve_partial(profile, configuration)
        return self._execute(
            repository, commit, solution_overrides, profile, "partial", resolved
        )

    def _execute(
        self, repository, commit, solution_overrides, profile, scope, configuration
    ):
        run = self.runs.create(repository, commit, scope, profile, configuration)
        try:
            run.update(request={"solution_overrides": solution_overrides})
            dataset_results = []
            first_input = None
            for index, recipe in enumerate(configuration["datasets"]):
                cached = self.dataset_cache.load(recipe)
                selected = select_population(cached, recipe["execution_population"])
                solution_input, ground_truth = separate_labels(selected)
                if first_input is None:
                    first_input = solution_input
                safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", recipe["name"])
                artifacts = run.directory / "datasets" / f"{index:02d}_{safe_name}"
                execution = self.solution_runner.execute(
                    repository=repository,
                    commit=commit,
                    threads=solution_input,
                    solution_overrides=solution_overrides,
                    solution_config=configuration["solution"],
                    artifact_directory=artifacts,
                )
                run.update(solution={"verified_commit": execution["verified_commit"]})
                if "predictions" in execution:
                    parsed = {
                        "predictions": execution.pop("predictions"),
                        "errors": execution.pop("prediction_errors"),
                    }
                else:
                    parsed = parse_prediction_jsonl(execution["output_path"])
                result = {
                    "name": recipe["name"],
                    "input_threads": solution_input,
                    "ground_truth": ground_truth,
                    "predictions": parsed["predictions"],
                    "prediction_errors": parsed["errors"],
                    "execution": execution,
                }
                dataset_results.append(result)
                observation_path = run.write_artifact(
                    f"datasets/{index:02d}_{safe_name}/observation.json", result
                )
                run.update(artifacts={f"dataset_{index}": observation_path})

            negative = self.solution_runner.execute_negative_scenarios(
                repository=repository,
                commit=commit,
                threads=first_input or [],
                solution_overrides=solution_overrides,
                solution_config=configuration["solution"],
                artifact_directory=run.directory / "negative-scenarios",
            )
            run.write_artifact("negative-scenarios/observations.json", negative)
            metrics = compute_metrics(dataset_results, negative)
            response = build_response(
                run.run_id,
                run.artifacts_location,
                profile,
                scope,
                configuration,
                metrics,
            )
            run.write_artifact(
                "evaluation.json", {"datasets": dataset_results, "negative": negative}
            )
            run.complete(response, metrics)
            return response
        except KeyboardInterrupt as error:
            run.abort(redact_text(f"Validation interrupted: {error}"))
            raise
        except Exception as error:
            run.fail(redact_text(f"{type(error).__name__}: {error}"))
            message = redact_text(
                f"Validation run {run.run_id} failed; artifacts: {run.artifacts_location}; {error}"
            )
            raise ValidationRunError(
                message, run.run_id, run.artifacts_location
            ) from error
