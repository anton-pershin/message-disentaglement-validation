import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from message_disentaglement_validation.metrics import (
    build_response,
    compute_metrics,
    compute_pairwise_quality,
    parse_prediction_jsonl,
)
from message_disentaglement_validation.profiles import ProfileRegistry

ROOT = Path(__file__).resolve().parents[1]


class PredictionParserTests(unittest.TestCase):
    def test_parses_utf8_jsonl_and_preserves_thread_and_message_positions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "predictions.jsonl"
            rows = [
                {
                    "messages": [
                        {
                            "text": "héllo",
                            "person_id": "p0",
                            "predicted_conversation_id": "x",
                        }
                    ]
                },
                {
                    "messages": [
                        {
                            "text": "world",
                            "person_id": "p1",
                            "predicted_conversation_id": "y",
                        }
                    ]
                },
            ]
            path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )

            parsed = parse_prediction_jsonl(path)

            self.assertEqual(parsed["predictions"], rows)
            self.assertEqual(parsed["errors"], [])

    def test_reports_malformed_json_schema_errors_and_invalid_utf8(self):
        invalid_rows = [
            b"{not json}\n",
            b'{"messages":[]}\n',
            b'{"messages":[{"text":"x","person_id":"p"}]}\n',
            b'{"messages":[{"text":"x","person_id":"p","predicted_conversation_id":""}]}\n',
            b'{"messages":[{"text":"x","person_id":"p","predicted_conversation_id":1}]}\n',
            b'{"messages":[{"text":"x","person_id":"p","predicted_conversation_id":"c","source_conversation_id":"secret"}]}\n',
            b"\xff\n",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "predictions.jsonl"
            for content in invalid_rows:
                with self.subTest(content=content):
                    path.write_bytes(content)
                    parsed = parse_prediction_jsonl(path)
                    self.assertTrue(parsed["errors"])

            parsed = parse_prediction_jsonl(Path(directory) / "missing.jsonl")
            self.assertTrue(parsed["errors"])
            self.assertEqual(parsed["predictions"], [])


def labelled_thread(labels, key, prefix=""):
    return {
        "messages": [
            {
                "text": f"{prefix}{index}",
                "person_id": f"p{index}",
                key: label,
            }
            for index, label in enumerate(labels)
        ]
    }


class PairwiseQualityTests(unittest.TestCase):
    def test_macro_pairwise_metrics_and_label_renamed_exact_recovery(self):
        ground_truth = [
            labelled_thread(["g0", "g0", "g1", "g1"], "source_conversation_id", "a"),
            labelled_thread(["g2", "g2"], "source_conversation_id", "b"),
        ]
        predictions = [
            labelled_thread(["p0", "p0", "p0", "p1"], "predicted_conversation_id", "a"),
            labelled_thread(["renamed", "renamed"], "predicted_conversation_id", "b"),
        ]

        metrics = compute_pairwise_quality(ground_truth, predictions)

        self.assertAlmostEqual(metrics["VM6"], 2 / 3)
        self.assertAlmostEqual(metrics["VM7"], 0.75)
        self.assertAlmostEqual(metrics["VM8"], 0.7)
        self.assertEqual(metrics["VM9"], 0.5)

    def test_all_degenerate_pair_cases_are_defined(self):
        cases = [
            (["a", "b"], ["x", "y"], (1.0, 1.0, 1.0, 1.0)),
            (["a", "b"], ["x", "x"], (0.0, 1.0, 0.0, 0.0)),
            (["a", "a"], ["x", "y"], (0.0, 0.0, 0.0, 0.0)),
        ]
        for ground_labels, predicted_labels, expected in cases:
            with self.subTest(ground=ground_labels, predicted=predicted_labels):
                metrics = compute_pairwise_quality(
                    [labelled_thread(ground_labels, "source_conversation_id")],
                    [labelled_thread(predicted_labels, "predicted_conversation_id")],
                )
                self.assertEqual(
                    tuple(metrics[name] for name in ("VM6", "VM7", "VM8", "VM9")),
                    expected,
                )


def genuine_negative_observation():
    return {
        "applicable": True,
        "success": False,
        "output_exists": False,
        "error": "invalid input rejected",
        "returncode": 2,
        "timed_out": False,
    }


class MetricComputationTests(unittest.TestCase):
    def valid_dataset_result(self):
        ground_truth = [
            labelled_thread(["g0", "g0", "g1"], "source_conversation_id", "a"),
            labelled_thread(["g2", "g3"], "source_conversation_id", "b"),
        ]
        input_threads = deepcopy(ground_truth)
        for thread in input_threads:
            for message in thread["messages"]:
                del message["source_conversation_id"]
        predictions = [
            labelled_thread(["x", "x", "y"], "predicted_conversation_id", "a"),
            labelled_thread(["z0", "z1"], "predicted_conversation_id", "b"),
        ]
        return {
            "name": "fixture",
            "ground_truth": ground_truth,
            "input_threads": input_threads,
            "predictions": predictions,
            "prediction_errors": [],
            "execution": {"success": True, "output_exists": True},
        }

    def test_computes_vm1_through_vm10_for_complete_cross_dataset_execution(self):
        metrics = compute_metrics(
            [self.valid_dataset_result()],
            {"invalid_configuration": genuine_negative_observation()},
        )

        self.assertEqual(set(metrics), {f"VM{index}" for index in range(1, 11)})
        for outcome in metrics.values():
            self.assertEqual(outcome["computation_status"], "computed", outcome)
        self.assertTrue(metrics["VM1"]["computed_value"])
        self.assertEqual(metrics["VM2"]["computed_value"], 1.0)
        self.assertEqual(metrics["VM3"]["computed_value"], 1.0)
        self.assertTrue(metrics["VM4"]["computed_value"])
        self.assertTrue(metrics["VM5"]["computed_value"])
        self.assertEqual(metrics["VM8"]["computed_value"], 1.0)
        self.assertEqual(metrics["VM9"]["computed_value"], 1.0)
        self.assertTrue(metrics["VM10"]["computed_value"])

    def test_schema_invalid_prediction_records_fail_cleanly(self):
        invalid_records = [
            [],
            {"messages": None},
            {"messages": [None]},
            {"messages": ["wrong-message-type"]},
            {"messages": [1]},
            "scalar-record",
            7,
            None,
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "predictions.jsonl"
            for record in invalid_records:
                with self.subTest(record=record):
                    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
                    parsed = parse_prediction_jsonl(path)
                    self.assertEqual(parsed["predictions"], [record])
                    self.assertTrue(parsed["errors"])
                    result = self.valid_dataset_result()
                    result["ground_truth"] = result["ground_truth"][:1]
                    result["input_threads"] = result["input_threads"][:1]
                    result["predictions"] = parsed["predictions"]
                    result["prediction_errors"] = parsed["errors"]

                    metrics = compute_metrics([result], {})

                    self.assertFalse(metrics["VM1"]["computed_value"])
                    self.assertEqual(metrics["VM2"]["computed_value"], 0.0)
                    self.assertEqual(metrics["VM3"]["computed_value"], 0.0)
                    self.assertFalse(metrics["VM4"]["computed_value"])
                    for name in ("VM6", "VM7", "VM8", "VM9"):
                        self.assertEqual(
                            metrics[name]["computation_status"], "failed_to_compute"
                        )
                        self.assertTrue(metrics[name]["error_message"])

    def test_identical_threads_use_positional_alignment_without_coverage_loss(self):
        result = self.valid_dataset_result()
        result["ground_truth"] = [
            result["ground_truth"][0],
            deepcopy(result["ground_truth"][0]),
        ]
        result["input_threads"] = [
            result["input_threads"][0],
            deepcopy(result["input_threads"][0]),
        ]
        result["predictions"] = [
            result["predictions"][0],
            deepcopy(result["predictions"][0]),
        ]

        metrics = compute_metrics([result], {})

        self.assertEqual(metrics["VM2"]["computed_value"], 1.0)
        self.assertEqual(metrics["VM3"]["computed_value"], 1.0)
        self.assertTrue(metrics["VM4"]["computed_value"])
        for name in ("VM6", "VM7", "VM8", "VM9"):
            self.assertEqual(metrics[name]["computation_status"], "computed")
            self.assertEqual(metrics[name]["computed_value"], 1.0)

    def test_reordered_threads_fail_quality_and_invalidate_integrity_criteria(self):
        result = self.valid_dataset_result()
        result["predictions"].reverse()

        metrics = compute_metrics([result], {})

        for name in ("VM2", "VM3", "VM4"):
            self.assertEqual(metrics[name]["computation_status"], "computed")
        for name in ("VM6", "VM7", "VM8", "VM9"):
            self.assertEqual(metrics[name]["computation_status"], "failed_to_compute")
            self.assertIn("alignment", metrics[name]["error_message"])
        configuration = ProfileRegistry(ROOT / "config" / "profiles").configuration(
            "default"
        )
        response = build_response("r", "/r", "default", "full", configuration, metrics)
        self.assertEqual(response["AC1"]["status"], "invalid")
        self.assertEqual(response["AC2"]["status"], "invalid")

    def test_equal_cardinality_duplicate_thread_fails_quality(self):
        result = self.valid_dataset_result()
        result["predictions"][1] = deepcopy(result["predictions"][0])

        metrics = compute_metrics([result], {})

        for name in ("VM6", "VM7", "VM8", "VM9"):
            self.assertEqual(metrics[name]["computation_status"], "failed_to_compute")
            self.assertIn("alignment", metrics[name]["error_message"])

    def test_missing_and_duplicate_threads_fail_coverage_and_quality_without_losing_metrics(
        self,
    ):
        for mode in ("missing", "duplicate"):
            with self.subTest(mode=mode):
                result = self.valid_dataset_result()
                result["ground_truth"] = result["ground_truth"][:1]
                result["input_threads"] = result["input_threads"][:1]
                first_prediction = result["predictions"][0]
                result["predictions"] = (
                    [] if mode == "missing" else [first_prediction, first_prediction]
                )

                metrics = compute_metrics([result], {})

                self.assertEqual(
                    metrics["VM2"]["computed_value"], 0.0 if mode == "missing" else 1.0
                )
                self.assertEqual(
                    metrics["VM3"]["computed_value"], 0.0 if mode == "missing" else 1.0
                )
                self.assertFalse(metrics["VM4"]["computed_value"])
                for name in ("VM6", "VM7", "VM8", "VM9"):
                    self.assertEqual(
                        metrics[name]["computation_status"], "failed_to_compute"
                    )
                    self.assertTrue(metrics[name]["error_message"])

    def test_cross_dataset_prediction_compensation_fails_quality_and_integrity(self):
        first = self.valid_dataset_result()
        first["name"] = "first"
        first["ground_truth"] = first["ground_truth"][:1]
        first["input_threads"] = first["input_threads"][:1]
        first["predictions"] = []
        second = self.valid_dataset_result()
        second["name"] = "second"
        second["ground_truth"] = second["ground_truth"][:1]
        second["input_threads"] = second["input_threads"][:1]
        second["predictions"] = [second["predictions"][0]] * 2

        metrics = compute_metrics([first, second], {})

        for name in ("VM6", "VM7", "VM8", "VM9"):
            self.assertEqual(
                metrics[name]["computation_status"], "failed_to_compute", metrics[name]
            )
            self.assertIn("align", metrics[name]["error_message"])
        configuration = ProfileRegistry(ROOT / "config" / "profiles").configuration(
            "default"
        )
        response = build_response("r", "/r", "default", "full", configuration, metrics)
        self.assertEqual(response["AC1"]["status"], "invalid")
        self.assertEqual(response["AC2"]["status"], "invalid")

    def test_partial_message_prediction_retains_positional_coverage(self):
        result = self.valid_dataset_result()
        result["ground_truth"] = result["ground_truth"][:1]
        result["input_threads"] = result["input_threads"][:1]
        result["predictions"] = result["predictions"][:1]
        result["predictions"][0]["messages"] = result["predictions"][0]["messages"][:2]

        metrics = compute_metrics([result], {})

        self.assertEqual(metrics["VM2"]["computed_value"], 1.0)
        self.assertEqual(metrics["VM3"]["computed_value"], 2 / 3)
        self.assertFalse(metrics["VM4"]["computed_value"])
        for name in ("VM6", "VM7", "VM8", "VM9"):
            self.assertEqual(metrics[name]["computation_status"], "failed_to_compute")

    def test_missing_and_duplicate_messages_fail_completeness_and_quality(self):
        for mode in ("missing", "duplicate"):
            with self.subTest(mode=mode):
                result = self.valid_dataset_result()
                result["ground_truth"] = result["ground_truth"][:1]
                result["input_threads"] = result["input_threads"][:1]
                result["predictions"] = result["predictions"][:1]
                messages = result["predictions"][0]["messages"]
                if mode == "missing":
                    messages.pop()
                else:
                    messages.append(deepcopy(messages[-1]))

                metrics = compute_metrics([result], {})

                self.assertEqual(metrics["VM2"]["computed_value"], 1.0)
                self.assertEqual(
                    metrics["VM3"]["computed_value"],
                    2 / 3 if mode == "missing" else 1.0,
                )
                self.assertFalse(metrics["VM4"]["computed_value"])
                for name in ("VM6", "VM7", "VM8", "VM9"):
                    self.assertEqual(
                        metrics[name]["computation_status"], "failed_to_compute"
                    )

    def test_vm10_rejects_successful_or_undescriptive_negative_scenarios(self):
        observations = {
            "malformed_input": genuine_negative_observation()
            | {"success": True, "output_exists": True, "error": None, "returncode": 0}
        }
        self.assertFalse(
            compute_metrics([self.valid_dataset_result()], observations)["VM10"][
                "computed_value"
            ]
        )
        observations["malformed_input"].update(
            {"success": False, "output_exists": False, "error": None, "returncode": 2}
        )
        self.assertFalse(
            compute_metrics([self.valid_dataset_result()], observations)["VM10"][
                "computed_value"
            ]
        )
        observations["malformed_input"]["applicable"] = False
        self.assertFalse(
            compute_metrics([self.valid_dataset_result()], observations)["VM10"][
                "computed_value"
            ]
        )

    def test_vm10_rejects_an_empty_applicable_observation_set(self):
        self.assertFalse(
            compute_metrics([self.valid_dataset_result()], {})["VM10"]["computed_value"]
        )

    def test_vm10_rejects_timeouts_and_missing_or_zero_returncodes(self):
        observation = genuine_negative_observation()
        for changes in (
            {"timed_out": True, "returncode": None},
            {"returncode": None},
            {"returncode": 0},
        ):
            with self.subTest(changes=changes):
                candidate = observation | changes
                metrics = compute_metrics(
                    [self.valid_dataset_result()], {"malformed_input": candidate}
                )
                self.assertFalse(metrics["VM10"]["computed_value"])

    def test_vm5_checks_label_keys_not_message_text(self):
        result = self.valid_dataset_result()
        result["input_threads"][0]["messages"][0]["text"] = "source_conversation_id"
        metrics = compute_metrics([result], {})
        self.assertTrue(metrics["VM5"]["computed_value"])


class AcceptanceResponseTests(unittest.TestCase):
    def setUp(self):
        self.configuration = ProfileRegistry(
            Path(__file__).resolve().parents[1] / "config" / "profiles"
        ).configuration("default")
        dataset = MetricComputationTests().valid_dataset_result()
        self.metrics = compute_metrics(
            [dataset], {"invalid_configuration": genuine_negative_observation()}
        )

    def test_complete_response_accepts_all_conditions_with_registered_thresholds(self):
        response = build_response(
            run_id="run-1",
            artifacts_location="/runs/run-1",
            profile="default",
            validation_scope="full",
            configuration=self.configuration,
            metrics=self.metrics,
        )

        self.assertEqual(response["run_id"], "run-1")
        self.assertEqual(response["artifacts_location"], "/runs/run-1")
        self.assertEqual(response["profile"], "default")
        self.assertEqual(response["validation_scope"], "full")
        self.assertEqual(
            {key for key in response if key.startswith("AC")},
            {f"AC{i}" for i in range(1, 7)},
        )
        self.assertTrue(
            all(response[f"AC{i}"]["status"] == "accepted" for i in range(1, 7))
        )
        self.assertEqual(
            response["AC2"]["metrics_status"]["VM2"]["expected_value_or_threshold"], 1.0
        )
        self.assertEqual(
            response["AC4"]["metrics_status"]["VM8"]["expected_value_or_threshold"], 0.8
        )
        self.assertIsNone(response["AC1"]["metrics_status"]["VM1"]["error_message"])

    def test_rejected_metrics_make_valid_failed_metrics_invalid_and_scope_is_respected(
        self,
    ):
        rejected = deepcopy(self.metrics)
        rejected["VM8"]["computed_value"] = 0.79
        response = build_response(
            "r", "/r", "default", "partial", self.configuration, rejected
        )
        self.assertEqual(response["AC4"]["status"], "valid")
        self.assertEqual(
            response["AC4"]["metrics_status"]["VM8"]["acceptance_status"], "rejected"
        )

        failed = deepcopy(self.metrics)
        failed["VM9"] = {
            "computation_status": "failed_to_compute",
            "computed_value": None,
            "error_message": "missing prediction thread",
        }
        response = build_response(
            "r", "/r", "default", "partial", self.configuration, failed
        )
        self.assertEqual(response["AC5"]["status"], "invalid")
        self.assertIsNone(response["AC5"]["metrics_status"]["VM9"]["acceptance_status"])
        self.assertEqual(
            response["AC5"]["metrics_status"]["VM9"]["error_message"],
            "missing prediction thread",
        )

        scoped = deepcopy(self.configuration)
        scoped["acceptance_criteria"]["AC1"]["in_scope"] = False
        scoped["acceptance_criteria"]["AC6"]["in_scope"] = False
        response = build_response("r", "/r", "default", "partial", scoped, self.metrics)
        self.assertNotIn("AC1", response)
        self.assertNotIn("AC6", response)
        self.assertEqual(response["validation_scope"], "partial")


if __name__ == "__main__":
    unittest.main()
