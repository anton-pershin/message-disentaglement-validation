"""Registered validation profile loading and partial-configuration validation."""

import copy
import math
import re
from pathlib import Path

import jsonschema
import yaml


class ProfileError(ValueError):
    """A profile is missing or does not satisfy its registered schema."""


def _require_finite(value, name, partial=False, path="configuration"):
    if isinstance(value, float) and not math.isfinite(value):
        kind = "partial" if partial else "profile"
        raise ProfileError(
            f"Invalid {kind} configuration for {name} at {path}: "
            "numeric values must be finite"
        )
    if isinstance(value, dict):
        for key, child in value.items():
            _require_finite(child, name, partial, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _require_finite(child, name, partial, f"{path}.{index}")


def _object(properties, required=None):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required if required is not None else properties),
        "additionalProperties": False,
    }


_POPULATION = _object(
    {
        "mode": {"type": "string", "enum": ["all", "first_n", "sample"]},
        "thread_count": {"type": "integer", "minimum": 1},
        "random_seed": {"type": "integer"},
    },
    ["mode"],
)
_POPULATION["allOf"] = [
    {
        "if": {"properties": {"mode": {"const": "all"}}},
        "then": {
            "not": {
                "anyOf": [{"required": ["thread_count"]}, {"required": ["random_seed"]}]
            }
        },
    },
    {
        "if": {"properties": {"mode": {"const": "first_n"}}},
        "then": {"required": ["thread_count"], "not": {"required": ["random_seed"]}},
    },
    {
        "if": {"properties": {"mode": {"const": "sample"}}},
        "then": {"required": ["thread_count", "random_seed"]},
    },
]

_CRITERIA = {
    "AC1": _object({"in_scope": {"type": "boolean"}}),
    "AC2": _object(
        {
            "in_scope": {"type": "boolean"},
            "thread_coverage": {"type": "number", "minimum": 0, "maximum": 1},
            "message_coverage": {"type": "number", "minimum": 0, "maximum": 1},
        }
    ),
    "AC3": _object({"in_scope": {"type": "boolean"}}),
    "AC4": _object(
        {
            "in_scope": {"type": "boolean"},
            "threshold": {"type": "number", "minimum": 0, "maximum": 1},
        }
    ),
    "AC5": _object(
        {
            "in_scope": {"type": "boolean"},
            "threshold": {"type": "number", "minimum": 0, "maximum": 1},
        }
    ),
    "AC6": _object({"in_scope": {"type": "boolean"}}),
}

PROFILE_SCHEMA = _object(
    {
        "datasets": {
            "type": "array",
            "minItems": 1,
            "items": _object(
                {
                    "name": {"type": "string", "minLength": 1},
                    "source": _object(
                        {
                            "name": {"type": "string", "minLength": 1},
                            "revision": {"type": "string", "minLength": 1},
                            "split": {"type": "string", "minLength": 1},
                        }
                    ),
                    "generator": _object(
                        {
                            "repository": {"type": "string", "minLength": 1},
                            "revision": {"type": "string", "minLength": 1},
                        }
                    ),
                    "generation": _object(
                        {
                            "random_seed": {"type": "integer"},
                            "min_turn_count": {"type": "integer", "minimum": 1},
                            "max_words_per_message": {"type": "integer", "minimum": 1},
                            "group_size_range": {
                                "type": "array",
                                "items": {"type": "integer", "minimum": 1},
                                "minItems": 2,
                                "maxItems": 2,
                            },
                        }
                    ),
                    "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "execution_population": _POPULATION,
                }
            ),
        },
        "solution": _object(
            {
                "python": {"type": "string", "minLength": 1},
                "requirements": {"type": "string", "minLength": 1},
                "allowed_repositories": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "minLength": 1},
                },
                "negative_scenarios": _object(
                    {
                        "invalid_configuration": {"type": "boolean"},
                        "malformed_input": {"type": "boolean"},
                        "unavailable_external_api": {"enum": [True, False, "auto"]},
                    }
                ),
            }
        ),
        "acceptance_criteria": _object(_CRITERIA),
    }
)


class ProfileRegistry:
    """Load registered YAML profiles without exposing mutable internal state."""

    _SAFE_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?$")

    def __init__(self, profiles_directory):
        self.profiles_directory = Path(profiles_directory)

    @classmethod
    def _validate_name(cls, name):
        if (
            not isinstance(name, str)
            or not cls._SAFE_NAME.fullmatch(name)
            or ".." in name
        ):
            raise ProfileError(f"Invalid validation profile name: {name}")

    @staticmethod
    def _validate_schema(configuration, name, partial=False):
        _require_finite(configuration, name, partial)
        try:
            jsonschema.Draft202012Validator(PROFILE_SCHEMA).validate(configuration)
        except jsonschema.ValidationError as error:
            location = (
                ".".join(str(part) for part in error.absolute_path) or "configuration"
            )
            kind = "partial" if partial else "profile"
            raise ProfileError(
                f"Invalid {kind} configuration for {name} at {location}: {error.message}"
            ) from error

    def configuration(self, name):
        self._validate_name(name)
        path = self.profiles_directory / f"{name}.yaml"
        if not path.is_file():
            raise ProfileError(f"Unregistered validation profile: {name}")
        with path.open("r", encoding="utf-8") as stream:
            configuration = yaml.safe_load(stream)
        if not isinstance(configuration, dict):
            raise ProfileError(f"Profile {name} must contain a mapping")
        self._validate_schema(configuration, name)
        return copy.deepcopy(configuration)

    def schema(self, name):
        self.configuration(name)
        return copy.deepcopy(PROFILE_SCHEMA)

    def resolve_partial(self, name, configuration):
        registered = self.configuration(name)
        self._validate_schema(configuration, name, partial=True)
        if (
            configuration["solution"]["allowed_repositories"]
            != registered["solution"]["allowed_repositories"]
        ):
            raise ProfileError(
                "solution.allowed_repositories cannot change during partial validation"
            )
        return copy.deepcopy(configuration)
