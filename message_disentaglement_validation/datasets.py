"""Immutable JSONL dataset caching and execution-population preparation."""

import copy
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path


class DatasetError(ValueError):
    """A dataset recipe, cache entry, or population is invalid."""


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cache_identity(recipe):
    return {
        key: recipe[key]
        for key in ("source", "generator", "generation", "expected_sha256")
    }


class GitDatasetGenerator:
    """Run slam-datagen's registered generator from an isolated exact checkout."""

    def __init__(self, work_directory):
        self.work_directory = Path(work_directory)

    def __call__(self, recipe, destination):
        checkout = self.work_directory / uuid.uuid4().hex
        checkout.parent.mkdir(parents=True, exist_ok=True)
        generator = recipe["generator"]
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--no-checkout",
                generator["repository"],
                str(checkout),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(checkout),
                "checkout",
                "--quiet",
                "--detach",
                generator["revision"],
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        verified = subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
        ).strip()
        if verified != generator["revision"]:
            raise DatasetError(
                f"Generator revision mismatch: requested {generator['revision']}, got {verified}"
            )
        generation = recipe["generation"]
        arguments = [
            f"source_dataset={recipe['source']['name']}",
            f"source_revision={recipe['source']['revision']}",
            f"source_split={recipe['source']['split']}",
            f"random_seed={generation['random_seed']}",
            f"min_turn_count={generation['min_turn_count']}",
            f"max_words_per_message={generation['max_words_per_message']}",
            "group_size_range=["
            + ",".join(str(value) for value in generation["group_size_range"])
            + "]",
            f"output_file={Path(destination).resolve()}",
            "preview_samples=0",
        ]
        environment = os.environ.copy()
        environment["PYTHONPATH"] = (
            str(checkout) + os.pathsep + environment.get("PYTHONPATH", "")
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "slam_datagen.scripts.generate_daily_dialog_disentanglement",
                *arguments,
            ],
            cwd=checkout,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            raise DatasetError(
                "Dataset generator failed: "
                + (completed.stderr or completed.stdout).strip()
            )


class DatasetCache:
    """Generate each immutable dataset identity once and verify every reuse."""

    def __init__(self, cache_directory, generator=None):
        self.cache_directory = Path(cache_directory)
        self.generator = generator or GitDatasetGenerator(
            self.cache_directory / "generator-work"
        )

    def path_for(self, recipe):
        identity = json.dumps(
            _cache_identity(recipe),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return self.cache_directory / f"{hashlib.sha256(identity).hexdigest()}.jsonl"

    def load(self, recipe):
        path = self.path_for(recipe)
        if not path.exists():
            self._generate(recipe, path)
        if _sha256(path) != recipe["expected_sha256"]:
            raise DatasetError(f"Dataset SHA-256 mismatch for {recipe['name']}: {path}")
        threads = []
        with path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                try:
                    threads.append(json.loads(line))
                except json.JSONDecodeError as error:
                    raise DatasetError(
                        f"Malformed cached JSONL at line {line_number}: {path}"
                    ) from error
        return threads

    def _generate(self, recipe, path):
        if self.generator is None:
            raise DatasetError(
                f"No generator configured for cache miss: {recipe['name']}"
            )
        self.cache_directory.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.cache_directory, suffix=".tmp"
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            self.generator(recipe, temporary)
            if _sha256(temporary) != recipe["expected_sha256"]:
                raise DatasetError(
                    f"Generated dataset SHA-256 mismatch for {recipe['name']}"
                )
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()


def select_population(threads, population):
    """Select an execution subset without changing the complete cached dataset."""
    mode = population["mode"]
    if mode == "all":
        return copy.deepcopy(threads)
    count = population["thread_count"]
    if count < 1 or count > len(threads):
        raise DatasetError(
            f"thread_count must be between 1 and the dataset size ({len(threads)})"
        )
    if mode == "first_n":
        return copy.deepcopy(threads[:count])
    if mode == "sample":
        selected = random.Random(population["random_seed"]).sample(threads, count)
        return copy.deepcopy(selected)
    raise DatasetError(f"Unsupported execution population mode: {mode}")


def separate_labels(threads):
    """Return label-free solution threads and an independent ground-truth copy."""
    ground_truth = copy.deepcopy(threads)
    solution_input = copy.deepcopy(threads)

    def remove_labels(value):
        if isinstance(value, dict):
            value.pop("source_conversation_id", None)
            for child in value.values():
                remove_labels(child)
        elif isinstance(value, list):
            for child in value:
                remove_labels(child)

    remove_labels(solution_input)
    return solution_input, ground_truth
