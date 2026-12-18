"""Prediction parsing and validation metric computation."""

import json
from itertools import combinations
from pathlib import Path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _schema_error(record):
    if not isinstance(record, dict) or set(record) != {"messages"}:
        return "prediction record must contain only a messages list"
    messages = record["messages"]
    if not isinstance(messages, list) or not messages:
        return "messages must be a non-empty list"
    required = {"text", "person_id", "predicted_conversation_id"}
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or set(message) != required:
            return (
                f"message {index} must contain exactly text, person_id, "
                "and predicted_conversation_id"
            )
        if not isinstance(message["text"], str) or not isinstance(
            message["person_id"], str
        ):
            return f"message {index} text and person_id must be strings"
        prediction = message["predicted_conversation_id"]
        if not isinstance(prediction, str) or not prediction.strip():
            return (
                f"message {index} predicted_conversation_id must be a non-empty string"
            )
    return None


def parse_prediction_jsonl(path):
    """Parse prediction JSONL while retaining records and line-oriented errors."""
    predictions = []
    errors = []
    try:
        lines = Path(path).read_bytes().splitlines()
    except OSError as error:
        return {
            "predictions": [],
            "errors": [f"Prediction file is unreadable: {error}"],
        }
    for line_number, raw_line in enumerate(lines, 1):
        try:
            line = raw_line.decode("utf-8")
            record = json.loads(line, object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            errors.append(f"Line {line_number}: invalid prediction: {error}")
            continue
        predictions.append(record)
        schema_error = _schema_error(record)
        if schema_error:
            errors.append(f"Line {line_number}: {schema_error}")
    return {"predictions": predictions, "errors": errors}


def _same_pairs(messages, label_key):
    return {
        (left, right)
        for left, right in combinations(range(len(messages)), 2)
        if messages[left][label_key] == messages[right][label_key]
    }


def _partition(messages, label_key):
    groups = {}
    for index, message in enumerate(messages):
        groups.setdefault(message[label_key], set()).add(index)
    return {frozenset(group) for group in groups.values()}


def _require_exact_alignment(ground_truth, predictions):
    if not ground_truth or len(ground_truth) != len(predictions):
        raise ValueError(
            "Quality metrics require aligned non-empty input and prediction threads"
        )
    for thread_index, (truth_thread, prediction_thread) in enumerate(
        zip(ground_truth, predictions)
    ):
        truth = truth_thread["messages"]
        predicted = prediction_thread["messages"]
        if not truth or len(truth) != len(predicted):
            raise ValueError(
                f"Quality metrics require exact message alignment in thread {thread_index}"
            )
        for message_index, (truth_message, predicted_message) in enumerate(
            zip(truth, predicted)
        ):
            if any(
                predicted_message.get(field) != truth_message[field]
                for field in ("text", "person_id")
            ):
                raise ValueError(
                    "Quality metrics require exact text/person_id alignment at "
                    f"thread {thread_index}, message {message_index}"
                )


def compute_pairwise_quality(ground_truth, predictions):
    """Compute VM6-VM9 as macro averages over exactly aligned threads."""
    _require_exact_alignment(ground_truth, predictions)
    per_thread = []
    exact = []
    for truth_thread, prediction_thread in zip(ground_truth, predictions):
        truth = truth_thread["messages"]
        predicted = prediction_thread["messages"]
        if not truth or len(truth) != len(predicted):
            raise ValueError("Quality metrics require complete message alignment")
        ground_pairs = _same_pairs(truth, "source_conversation_id")
        predicted_pairs = _same_pairs(predicted, "predicted_conversation_id")
        intersection = len(ground_pairs & predicted_pairs)
        if predicted_pairs:
            precision = intersection / len(predicted_pairs)
        else:
            precision = 1.0 if not ground_pairs else 0.0
        recall = 1.0 if not ground_pairs else intersection / len(ground_pairs)
        f1 = (
            0.0
            if precision == 0 and recall == 0
            else 2 * precision * recall / (precision + recall)
        )
        per_thread.append((precision, recall, f1))
        exact.append(
            _partition(truth, "source_conversation_id")
            == _partition(predicted, "predicted_conversation_id")
        )
    count = len(per_thread)
    return {
        "VM6": sum(values[0] for values in per_thread) / count,
        "VM7": sum(values[1] for values in per_thread) / count,
        "VM8": sum(values[2] for values in per_thread) / count,
        "VM9": sum(exact) / count,
    }


def _computed(value):
    return {
        "computation_status": "computed",
        "computed_value": value,
        "error_message": None,
    }


def _failed(message):
    return {
        "computation_status": "failed_to_compute",
        "computed_value": None,
        "error_message": message,
    }


def _has_source_labels(value):
    if isinstance(value, dict):
        return "source_conversation_id" in value or any(
            _has_source_labels(child) for child in value.values()
        )
    if isinstance(value, list):
        return any(_has_source_labels(child) for child in value)
    return False


def compute_metrics(dataset_results, negative_observations):
    """Compute VM1-VM10 from retained execution and prediction observations."""
    thread_total = 0
    covered_threads = 0
    message_total = 0
    complete_messages = 0
    preservation = True
    for result in dataset_results:
        inputs = result["input_threads"]
        predictions = result["predictions"]
        has_aligned_thread_count = len(inputs) == len(predictions)
        if not has_aligned_thread_count:
            preservation = False
        for thread_index, input_thread in enumerate(inputs):
            thread_total += 1
            messages = input_thread["messages"]
            message_total += len(messages)
            if thread_index >= len(predictions):
                continue
            prediction = predictions[thread_index]
            if not isinstance(prediction, dict) or not isinstance(
                prediction.get("messages"), list
            ):
                preservation = False
                continue
            predicted_messages = prediction["messages"]
            if len(predicted_messages) != len(messages):
                preservation = False
            if _schema_error(prediction) is None:
                covered_threads += 1
            for input_message, predicted in zip(messages, predicted_messages):
                if not isinstance(predicted, dict):
                    preservation = False
                    continue
                valid_id = isinstance(
                    predicted.get("predicted_conversation_id"), str
                ) and bool(predicted["predicted_conversation_id"].strip())
                if (
                    valid_id
                    and predicted.get("text") == input_message["text"]
                    and predicted.get("person_id") == input_message["person_id"]
                ):
                    complete_messages += 1
                else:
                    preservation = False

    vm1 = all(
        result["execution"].get("output_exists", False)
        and not result["prediction_errors"]
        for result in dataset_results
    )
    vm2 = covered_threads / thread_total if thread_total else None
    vm3 = complete_messages / message_total if message_total else None
    vm4 = (
        preservation
        and covered_threads == thread_total
        and complete_messages == message_total
    )
    vm5 = bool(dataset_results) and all(
        result["execution"].get("success", False)
        and not _has_source_labels(result["input_threads"])
        for result in dataset_results
    )
    outcomes = {
        "VM1": _computed(vm1),
        "VM2": (
            _computed(vm2) if vm2 is not None else _failed("No input threads selected")
        ),
        "VM3": (
            _computed(vm3) if vm3 is not None else _failed("No input messages selected")
        ),
        "VM4": _computed(vm4),
        "VM5": _computed(vm5),
    }

    quality_error = None
    if not dataset_results:
        quality_error = "No datasets executed"
    else:
        for result in dataset_results:
            if result["prediction_errors"]:
                quality_error = "; ".join(result["prediction_errors"])
                break
    if quality_error is None:
        try:
            for result in dataset_results:
                _require_exact_alignment(result["ground_truth"], result["predictions"])
            quality = compute_pairwise_quality(
                [
                    thread
                    for result in dataset_results
                    for thread in result["ground_truth"]
                ],
                [
                    thread
                    for result in dataset_results
                    for thread in result["predictions"]
                ],
            )
            outcomes.update({name: _computed(value) for name, value in quality.items()})
        except (KeyError, TypeError, ValueError) as error:
            quality_error = str(error)
    if quality_error is not None:
        outcomes.update(
            {name: _failed(quality_error) for name in ("VM6", "VM7", "VM8", "VM9")}
        )

    applicable = [
        observation
        for observation in negative_observations.values()
        if observation.get("applicable") is True
    ]
    vm10 = bool(applicable) and all(
        observation.get("success") is False
        and observation.get("timed_out") is False
        and isinstance(observation.get("returncode"), int)
        and not isinstance(observation.get("returncode"), bool)
        and observation["returncode"] != 0
        and bool(observation.get("error"))
        and observation.get("output_exists") is False
        for observation in applicable
    )
    outcomes["VM10"] = _computed(vm10)
    return outcomes


def _criterion_expectations(name, criterion_configuration):
    if name == "AC1":
        return {"VM1": True, "VM4": True}
    if name == "AC2":
        return {
            "VM2": criterion_configuration["thread_coverage"],
            "VM3": criterion_configuration["message_coverage"],
        }
    if name == "AC3":
        return {"VM5": True}
    if name == "AC4":
        return {"VM8": criterion_configuration["threshold"]}
    if name == "AC5":
        return {"VM9": criterion_configuration["threshold"]}
    if name == "AC6":
        return {"VM10": True}
    raise ValueError(f"Unknown acceptance criterion: {name}")


def build_response(
    run_id,
    artifacts_location,
    profile,
    validation_scope,
    configuration,
    metrics,
):
    """Apply resolved thresholds and derive all in-scope criterion statuses."""
    response = {
        "run_id": run_id,
        "artifacts_location": artifacts_location,
        "profile": profile,
        "validation_scope": validation_scope,
    }
    for name, criterion_configuration in configuration["acceptance_criteria"].items():
        if not criterion_configuration["in_scope"]:
            continue
        metric_statuses = {}
        for metric_name, expected in _criterion_expectations(
            name, criterion_configuration
        ).items():
            outcome = metrics[metric_name]
            computed = outcome["computation_status"] == "computed"
            if not computed:
                acceptance_status = None
            elif isinstance(expected, bool):
                acceptance_status = (
                    "accepted" if outcome["computed_value"] is expected else "rejected"
                )
            else:
                acceptance_status = (
                    "accepted" if outcome["computed_value"] >= expected else "rejected"
                )
            metric_statuses[metric_name] = {
                "computation_status": outcome["computation_status"],
                "acceptance_status": acceptance_status,
                "computed_value": outcome["computed_value"],
                "expected_value_or_threshold": expected,
                "error_message": outcome["error_message"],
            }
        statuses = [metric["acceptance_status"] for metric in metric_statuses.values()]
        if any(status is None for status in statuses):
            criterion_status = "invalid"
        elif all(status == "accepted" for status in statuses):
            criterion_status = "accepted"
        else:
            criterion_status = "valid"
        if name in ("AC1", "AC2") and any(
            metrics[quality_name]["computation_status"] != "computed"
            for quality_name in ("VM6", "VM7", "VM8", "VM9")
        ):
            criterion_status = "invalid"
        response[name] = {"status": criterion_status, "metrics_status": metric_statuses}
    return response
