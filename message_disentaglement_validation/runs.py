"""Unique, append-only validation run evidence."""

import copy
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .security import redact_value


class RunEvidenceError(RuntimeError):
    """Run evidence is invalid or has already reached a terminal state."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write_json(path, value):
    path = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(
                redact_value(value),
                stream,
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
                sort_keys=True,
            )
            stream.write("\n")
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _deep_merge(target, changes):
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _validator_metadata(root):
    def git(*arguments):
        completed = subprocess.run(
            ["git", *arguments], cwd=root, check=False, capture_output=True, text=True
        )
        return completed.stdout.strip() if completed.returncode == 0 else None

    diff = git("diff", "HEAD", "--") or ""
    untracked = git("ls-files", "--others", "--exclude-standard") or ""
    for relative in untracked.splitlines():
        path = root / relative
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            content = "<binary or unreadable untracked file>"
        diff += f"\n--- /dev/null\n+++ b/{relative}\n{content}"
    return {
        "revision": git("rev-parse", "HEAD"),
        "uncommitted_diff": diff,
        "uncommitted_status": git("status", "--porcelain"),
    }


def _dependency_versions():
    versions = {}
    for package in ("PyYAML", "jsonschema", "requests", "datasets"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    return versions


@dataclass
class RunContext:
    run_id: str
    directory: Path

    @property
    def artifacts_location(self):
        return str(self.directory.resolve())

    def read(self):
        return json.loads((self.directory / "run.json").read_text(encoding="utf-8"))

    def _ensure_mutable(self):
        if self.read()["status"] != "running":
            raise RunEvidenceError(f"Terminal run evidence is immutable: {self.run_id}")

    def update(self, **changes):
        self._ensure_mutable()
        metadata = self.read()
        _deep_merge(metadata, changes)
        _write_json(self.directory / "run.json", metadata)

    def write_artifact(self, name, value):
        self._ensure_mutable()
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(path, value)
        return str(path.resolve())

    def complete(self, response, metrics):
        self._ensure_mutable()
        result_path = self.write_artifact("result.json", response)
        metrics_path = self.write_artifact("metrics.json", metrics)
        metadata = self.read()
        metadata.update({"status": "completed", "finished_at": _now()})
        metadata["artifacts"].update({"result": result_path, "metrics": metrics_path})
        _write_json(self.directory / "run.json", metadata)

    def fail(self, error):
        self._ensure_mutable()
        metadata = self.read()
        metadata.update(
            {"status": "failed", "finished_at": _now(), "error": str(error)}
        )
        _write_json(self.directory / "run.json", metadata)

    def abort(self, error="Validation aborted"):
        self._ensure_mutable()
        metadata = self.read()
        metadata.update(
            {"status": "aborted", "finished_at": _now(), "error": str(error)}
        )
        _write_json(self.directory / "run.json", metadata)


class RunRecorder:
    """Initialize a new run directory for every validation execution."""

    def __init__(self, runs_directory, validator_root):
        self.runs_directory = Path(runs_directory)
        self.validator_root = Path(validator_root)

    def create(self, repository, requested_commit, scope, base_profile, configuration):
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        run_id = f"{timestamp}_{uuid.uuid4().hex}"
        directory = self.runs_directory / run_id
        directory.mkdir(parents=True, exist_ok=False)
        metadata = {
            "run_id": run_id,
            "artifacts_location": str(directory.resolve()),
            "status": "running",
            "started_at": _now(),
            "finished_at": None,
            "solution": {
                "repository": repository,
                "requested_commit": requested_commit,
                "verified_commit": None,
            },
            "validator": _validator_metadata(self.validator_root),
            "validation_scope": scope,
            "base_profile": base_profile,
            "resolved_configuration": copy.deepcopy(configuration),
            "runtime": {
                "python": sys.version,
                "platform": platform.platform(),
                "dependencies": _dependency_versions(),
            },
            "artifacts": {"run": str((directory / "run.json").resolve())},
        }
        _write_json(directory / "run.json", metadata)
        return RunContext(run_id, directory)
