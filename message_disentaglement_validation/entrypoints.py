"""Shared command-line entry-point helpers."""

import json
import os
import sys
from pathlib import Path

import yaml

from .datasets import DatasetCache
from .engine import ValidationEngine
from .profiles import ProfileRegistry
from .runs import RunRecorder
from .security import redact_text, redact_value
from .solution_runner import SolutionRunner

ROOT = Path(__file__).resolve().parents[1]


def build_engine():
    runs = Path(os.environ.get("VALIDATION_RUNS_ROOT", ROOT / "runs"))
    return ValidationEngine(
        ROOT,
        profile_registry=ProfileRegistry(
            os.environ.get("VALIDATION_PROFILES_PATH", ROOT / "config" / "profiles")
        ),
        dataset_cache=DatasetCache(
            os.environ.get("VALIDATION_CACHE_ROOT", ROOT / ".cache" / "datasets")
        ),
        solution_runner=SolutionRunner(
            os.environ.get("VALIDATION_WORK_ROOT", ROOT / ".validation-work")
        ),
        run_recorder=RunRecorder(runs, ROOT),
    )


def parse_arguments(arguments, optional):
    values = {}
    for argument in arguments:
        if "=" not in argument:
            raise ValueError(f"Expected key=value argument: {argument}")
        key, value = argument.split("=", 1)
        if key in values:
            raise ValueError(f"Duplicate argument: {key}")
        values[key] = value
    allowed = {"repo", "commit", "output_json", *optional}
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"Unknown arguments: {', '.join(sorted(unknown))}")
    missing = {"repo", "commit", "output_json"} - set(values)
    if missing:
        raise ValueError(f"Missing arguments: {', '.join(sorted(missing))}")
    if any(not values[key] for key in ("repo", "commit", "output_json")):
        raise ValueError("repo, commit, and output_json must be non-empty")
    values.setdefault("solution_overrides", "")
    values.setdefault("profile", "default")
    return values


def write_response(path, response):
    try:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                redact_value(response), ensure_ascii=False, allow_nan=False, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        raise RuntimeError(
            f"Run {response.get('run_id')} could not write output_json; "
            f"artifacts: {response.get('artifacts_location')}; {error}"
        ) from error


def full_cli(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    try:
        values = parse_arguments(arguments, {"solution_overrides", "profile"})
        response = build_engine().validate(
            values["repo"],
            values["commit"],
            values["solution_overrides"],
            values["profile"],
        )
        write_response(values["output_json"], response)
        print(values["output_json"])
        return 0
    except Exception as error:
        print(redact_text(f"Validation failed: {error}"), file=sys.stderr)
        return 1


def partial_cli(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    try:
        values = parse_arguments(
            arguments, {"solution_overrides", "profile", "partial_config"}
        )
        if not values.get("partial_config"):
            raise ValueError("Missing non-empty argument: partial_config")
        with Path(values["partial_config"]).open("r", encoding="utf-8") as stream:
            configuration = yaml.safe_load(stream)
        if not isinstance(configuration, dict):
            raise ValueError("partial_config must contain a complete profile mapping")
        response = build_engine().validate_partial(
            values["repo"],
            values["commit"],
            configuration,
            values["solution_overrides"],
            values["profile"],
        )
        write_response(values["output_json"], response)
        print(values["output_json"])
        return 0
    except Exception as error:
        print(redact_text(f"Validation failed: {error}"), file=sys.stderr)
        return 1
