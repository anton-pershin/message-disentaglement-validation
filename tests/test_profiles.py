import tempfile
import unittest
from pathlib import Path

import yaml

from message_disentaglement_validation.profiles import ProfileError, ProfileRegistry

ROOT = Path(__file__).resolve().parents[1]


class ProfileRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = ProfileRegistry(ROOT / "config" / "profiles")

    def test_default_profile_mirrors_registered_recipe_and_thresholds(self):
        config = self.registry.configuration("default")

        self.assertEqual(
            config["datasets"],
            [
                {
                    "name": "daily_dialog_train_seed1337",
                    "source": {
                        "name": "li2017dailydialog/daily_dialog",
                        "revision": "refs/convert/parquet",
                        "split": "train",
                    },
                    "generator": {
                        "repository": "https://github.com/anton-pershin/slam-datagen",
                        "revision": "cc41cc610f2d88fc890425da27d922529adfbbd0",
                    },
                    "generation": {
                        "random_seed": 1337,
                        "min_turn_count": 10,
                        "max_words_per_message": 500,
                        "group_size_range": [2, 3],
                    },
                    "expected_sha256": "1fb8645d784b0a1c8816c471a41c66e8d768ec0530a3fad0fbcef8f1b6e2204e",
                    "execution_population": {"mode": "all"},
                }
            ],
        )
        self.assertEqual(config["acceptance_criteria"]["AC2"]["thread_coverage"], 1.0)
        self.assertEqual(
            config["solution"].get("allowed_repositories"),
            ["https://github.com/anton-pershin/message-disentaglement"],
        )
        self.assertEqual(config["acceptance_criteria"]["AC2"]["message_coverage"], 1.0)
        self.assertEqual(config["acceptance_criteria"]["AC4"]["threshold"], 0.8)
        self.assertEqual(config["acceptance_criteria"]["AC5"]["threshold"], 0.5)
        self.assertTrue(
            all(
                config["acceptance_criteria"][name]["in_scope"]
                for name in ("AC1", "AC2", "AC3", "AC4", "AC5", "AC6")
            )
        )

    def test_registry_rejects_unsafe_and_unknown_profile_names_for_every_lookup(self):
        for name in (
            "../default",
            "/etc/passwd",
            "nested/default",
            "..",
            ".",
            "missing",
        ):
            for operation in ("configuration", "schema", "resolve_partial"):
                with self.subTest(name=name, operation=operation):
                    arguments = (
                        (name,) if operation != "resolve_partial" else (name, {})
                    )
                    with self.assertRaises(ProfileError):
                        getattr(self.registry, operation)(*arguments)

    def test_registered_full_profile_must_satisfy_profile_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "default.yaml"
            path.write_text(yaml.safe_dump({"datasets": []}), encoding="utf-8")
            registry = ProfileRegistry(directory)
            for operation in ("configuration", "schema"):
                with self.subTest(operation=operation):
                    with self.assertRaisesRegex(
                        ProfileError, "Invalid profile configuration"
                    ):
                        getattr(registry, operation)("default")

    def test_partial_resolution_requires_a_complete_schema_valid_copy(self):
        modified = self.registry.configuration("default")
        modified["datasets"][0]["execution_population"] = {
            "mode": "first_n",
            "thread_count": 10,
        }
        resolved = self.registry.resolve_partial("default", modified)
        self.assertEqual(
            resolved["datasets"][0]["execution_population"]["thread_count"], 10
        )

        with self.assertRaises(ProfileError):
            self.registry.resolve_partial("default", {"datasets": []})
        modified["unknown"] = "not allowed"
        with self.assertRaises(ProfileError):
            self.registry.resolve_partial("default", modified)

    def test_registered_profile_rejects_non_finite_yaml_floats(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                configuration = self.registry.configuration("default")
                configuration["acceptance_criteria"]["AC2"]["thread_coverage"] = value
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "default.yaml"
                    path.write_text(yaml.safe_dump(configuration), encoding="utf-8")

                    with self.assertRaisesRegex(ProfileError, "finite"):
                        ProfileRegistry(directory).configuration("default")

    def test_partial_configuration_rejects_non_finite_floats(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                modified = self.registry.configuration("default")
                modified["acceptance_criteria"]["AC4"]["threshold"] = value

                with self.assertRaisesRegex(ProfileError, "finite"):
                    self.registry.resolve_partial("default", modified)

    def test_partial_validation_cannot_change_registered_repository_allowlist(self):
        modified = self.registry.configuration("default")
        modified["solution"]["allowed_repositories"] = [
            "https://example.invalid/untrusted"
        ]

        with self.assertRaisesRegex(ProfileError, "allowed_repositories cannot change"):
            self.registry.resolve_partial("default", modified)

        self.assertEqual(
            self.registry.configuration("default")["solution"]["allowed_repositories"],
            ["https://github.com/anton-pershin/message-disentaglement"],
        )

    def test_population_modes_reject_missing_and_extraneous_settings(self):
        invalid_populations = [
            {"mode": "all", "thread_count": 1},
            {"mode": "first_n"},
            {"mode": "first_n", "thread_count": 1, "random_seed": 4},
            {"mode": "sample", "thread_count": 1},
        ]
        for population in invalid_populations:
            with self.subTest(population=population):
                modified = self.registry.configuration("default")
                modified["datasets"][0]["execution_population"] = population
                with self.assertRaises(ProfileError):
                    self.registry.resolve_partial("default", modified)


if __name__ == "__main__":
    unittest.main()
