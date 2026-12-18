import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from message_disentaglement_validation.datasets import (
    DatasetCache,
    DatasetError,
    GitDatasetGenerator,
    select_population,
    separate_labels,
)

DATA = (
    b'{"messages":[{"text":"hello","person_id":"p0","source_conversation_id":"c0"}]}\n'
)


class CountingGenerator:
    def __init__(self, data=DATA):
        self.data = data
        self.calls = []

    def __call__(self, recipe, destination):
        self.calls.append(copy.deepcopy(recipe))
        Path(destination).write_bytes(self.data)


def recipe():
    return {
        "name": "fixture",
        "source": {"name": "source", "revision": "rev", "split": "train"},
        "generator": {"repository": "generator", "revision": "genrev"},
        "generation": {"random_seed": 7},
        "expected_sha256": hashlib.sha256(DATA).hexdigest(),
        "execution_population": {"mode": "all"},
    }


class DatasetCacheTests(unittest.TestCase):
    def test_cold_cache_generates_once_and_warm_cache_verifies_and_reuses(self):
        with tempfile.TemporaryDirectory() as directory:
            generator = CountingGenerator()
            cache = DatasetCache(directory, generator=generator)

            first = cache.load(recipe())
            second = cache.load(recipe())

            self.assertEqual(first, second)
            self.assertEqual(first[0]["messages"][0]["source_conversation_id"], "c0")
            self.assertEqual(len(generator.calls), 1)
            self.assertEqual(len(list(Path(directory).glob("*.jsonl"))), 1)

    def test_warm_cache_rejects_modified_bytes_without_regenerating(self):
        with tempfile.TemporaryDirectory() as directory:
            generator = CountingGenerator()
            cache = DatasetCache(directory, generator=generator)
            cache.load(recipe())
            cache.path_for(recipe()).write_bytes(b"{}\n")

            with self.assertRaises(DatasetError):
                cache.load(recipe())
            self.assertEqual(len(generator.calls), 1)

    def test_cache_key_excludes_population_but_includes_generation_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            generator = CountingGenerator()
            cache = DatasetCache(directory, generator=generator)
            cache.load(recipe())
            population_recipe = recipe()
            population_recipe["execution_population"] = {
                "mode": "first_n",
                "thread_count": 1,
            }
            cache.load(population_recipe)
            self.assertEqual(len(generator.calls), 1)
            self.assertEqual(
                cache.path_for(recipe()), cache.path_for(population_recipe)
            )

            changed_recipe = recipe()
            changed_recipe["generation"] = {"random_seed": 8}
            cache.load(changed_recipe)
            self.assertEqual(len(generator.calls), 2)


class GitDatasetGeneratorTests(unittest.TestCase):
    def test_generator_clones_and_executes_the_exact_registered_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "generator-repo"
            script = (
                repo
                / "slam_datagen"
                / "scripts"
                / "generate_daily_dialog_disentanglement.py"
            )
            script.parent.mkdir(parents=True)
            (repo / "slam_datagen" / "__init__.py").write_text("", encoding="utf-8")
            (repo / "slam_datagen" / "scripts" / "__init__.py").write_text(
                "", encoding="utf-8"
            )
            script.write_text(
                "import pathlib,sys\n"
                "a=dict(x.split('=',1) for x in sys.argv[1:])\n"
                "pathlib.Path(a['output_file']).write_text('first:'+a['random_seed'],encoding='utf-8')\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "config",
                    "user.email",
                    "test@example.invalid",
                ],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Test"], check=True
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "first"], check=True
            )
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            script.write_text(
                script.read_text(encoding="utf-8").replace("first:", "second:"),
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "second"], check=True
            )

            generator_recipe = recipe()
            generator_recipe["generation"] = {
                "random_seed": 7,
                "min_turn_count": 10,
                "max_words_per_message": 500,
                "group_size_range": [2, 3],
            }
            generator_recipe["generator"] = {
                "repository": str(repo),
                "revision": revision,
            }
            destination = root / "out.jsonl"
            GitDatasetGenerator(root / "work")(generator_recipe, destination)

            self.assertEqual(destination.read_text(encoding="utf-8"), "first:7")
            self.assertIsInstance(
                DatasetCache(root / "cache").generator, GitDatasetGenerator
            )


class PopulationTests(unittest.TestCase):
    def setUp(self):
        self.threads = [{"messages": [{"text": str(index)}]} for index in range(5)]

    def test_all_first_n_and_seeded_sample_select_from_complete_dataset(self):
        self.assertEqual(select_population(self.threads, {"mode": "all"}), self.threads)
        self.assertEqual(
            select_population(self.threads, {"mode": "first_n", "thread_count": 2}),
            self.threads[:2],
        )
        sampled = select_population(
            self.threads, {"mode": "sample", "thread_count": 3, "random_seed": 42}
        )
        self.assertEqual(len(sampled), 3)
        self.assertEqual(
            sampled,
            select_population(
                self.threads, {"mode": "sample", "thread_count": 3, "random_seed": 42}
            ),
        )

    def test_population_rejects_counts_outside_dataset(self):
        for count in (0, 6):
            with self.subTest(count=count), self.assertRaises(DatasetError):
                select_population(
                    self.threads, {"mode": "first_n", "thread_count": count}
                )

    def test_label_separation_preserves_ground_truth_and_only_cleans_solution_copy(
        self,
    ):
        threads = [
            {
                "messages": [
                    {
                        "text": "a",
                        "person_id": "p0",
                        "source_conversation_id": "secret-c0",
                    },
                    {
                        "text": "b",
                        "person_id": "p1",
                        "source_conversation_id": "secret-c1",
                    },
                ]
            }
        ]
        solution_input, ground_truth = separate_labels(threads)

        self.assertNotIn("source_conversation_id", solution_input[0]["messages"][0])
        self.assertNotIn("secret-c0", json.dumps(solution_input))
        self.assertEqual(
            ground_truth[0]["messages"][1]["source_conversation_id"], "secret-c1"
        )
        self.assertEqual(
            threads[0]["messages"][0]["source_conversation_id"], "secret-c0"
        )


if __name__ == "__main__":
    unittest.main()
