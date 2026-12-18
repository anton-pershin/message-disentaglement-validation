## message-disentaglement validation spec

### 1. Repo structure

#### 1.1 Solution subproject management repos
- `https://github.com/anton-pershin/message-disentaglement` — management repo for the only solution subproject served by this validator.

#### 1.2 Validation subproject implementation repos
- `https://github.com/anton-pershin/message-disentaglement-validation` — management repo and the only validation implementation repo.

#### 1.3. Architecture type
Pipeline architecture.

### 2. Validation metrics
- **VM1 — Prediction persistence valid (boolean).** True when the solution reports an output path, the file exists, and every output line is valid UTF-8 JSONL conforming to the documented prediction schema.
- **VM2 — Thread coverage (numeric, 0–1).** The fraction of input threads that have exactly one prediction record.
- **VM3 — Message assignment completeness (numeric, 0–1).** The fraction of input messages represented exactly once at their expected thread and message positions, with exactly one non-empty string `predicted_conversation_id`.
- **VM4 — Input preservation (boolean).** True when every input thread has exactly one prediction record and preserves its message count, message order, message text, and artificial person IDs exactly.
- **VM5 — Cross-dataset execution (boolean).** True when the same solution revision and method configuration execute successfully on every dataset in the active profile, with only input and output locations changed. The validator removes ground-truth labels before every solution execution.
- **VM6 — Macro pairwise precision (numeric, 0–1).** For each thread, compute the fraction of predicted same-conversation message pairs that are also same-conversation pairs in the ground truth. VM6 is the arithmetic mean over all threads.
- **VM7 — Macro pairwise recall (numeric, 0–1).** For each thread, compute the fraction of ground-truth same-conversation message pairs that are also predicted as same-conversation pairs. VM7 is the arithmetic mean over all threads.
- **VM8 — Macro pairwise F1 (numeric, 0–1).** The arithmetic mean of per-thread harmonic means of pairwise precision and recall.
- **VM9 — Exact thread recovery rate (numeric, 0–1).** The fraction of threads whose predicted message partition exactly equals the ground-truth partition, ignoring conversation-ID renaming.
- **VM10 — Descriptive failure reporting (boolean).** True only when at least one applicable validator-controlled negative scenario exists and every applicable scenario terminates promptly and unsuccessfully with `timed_out = false`, a non-null non-zero return code, a non-empty descriptive error, and no prediction output. An empty applicable set, including one produced only by disabled or inapplicable scenarios, is false. Scenarios cover invalid configuration, malformed input, and unavailable external inference APIs when used by the selected method.

For VM6–VM8, let `G` be the set of unordered ground-truth same-conversation message pairs in a thread and `P` the equivalent predicted set. If `P` is empty, precision is 1 when `G` is empty and 0 otherwise. If `G` is empty, recall is 1. F1 is 0 when precision and recall are both 0. These rules keep every metric defined for degenerate predictions.

VM6–VM9 are computed only after exact positional alignment: prediction and ground-truth thread counts and per-thread message counts must match, and every corresponding message must have identical `text` and `person_id`. Reordered, duplicate, missing, or otherwise misaligned predictions make all four quality metrics `failed_to_compute`; never zip misaligned predictions with ground truth. VM2–VM4 may remain computed as diagnostics, but a quality-alignment failure makes AC1 and AC2 `invalid`.

| FR/NFR | VMs |
|--------|-----|
| FR1 | VM5 |
| FR2 | VM1, VM3, VM4 |
| FR3 | VM1, VM2, VM3, VM4 |
| NFR1 | VM6, VM7, VM8, VM9 |
| NFR2 | VM10 |

### 3. Acceptance criteria
- **AC1 — Valid predictions that preserve the input.** `VM1 = true` and `VM4 = true`.
- **AC2 — Complete prediction coverage.** `VM2 ≥ AC2.thread_coverage` with default `1.0`, and `VM3 ≥ AC2.message_coverage` with default `1.0`.
- **AC3 — Dataset-independent execution.** `VM5 = true`.
- **AC4 — Satisfactory pairwise disentanglement quality.** `VM8 ≥ AC4.threshold` with default `0.80`.
- **AC5 — Satisfactory exact thread recovery.** `VM9 ≥ AC5.threshold` with default `0.50`.
- **AC6 — Descriptive failure reporting.** `VM10 = true`.

| FR/NFR | ACs |
|--------|-----|
| FR1 | AC3 |
| FR2 | AC1, AC2 |
| FR3 | AC1, AC2 |
| NFR1 | AC4, AC5 |
| NFR2 | AC6 |

VM6 and VM7 remain diagnostic metrics. AC4 evaluates VM8, the macro average of per-thread harmonic means of precision and recall, without imposing separate macro precision and macro recall thresholds.

The `0.80` and `0.50` quality thresholds are initial targets, not measured baselines. Full validation can change them only through a revision of the registered profile and this spec.

### 4. Validation profiles
| Profile | Solution subproject | Full-validation ACs | Threshold overrides |
|---------|---------------------|---------------------|---------------------|
| default | `https://github.com/anton-pershin/message-disentaglement` | AC1, AC2, AC3, AC4, AC5, AC6 | None; use the defaults from Section 3 |

The `default` profile uses all 1,417 threads in the registered dataset, containing 44,678 messages from 3,553 source conversations.

The registered dataset `daily_dialog_train_seed1337` is generated or verified using:
- **Generator:** `https://github.com/anton-pershin/slam-datagen`
- **Generator revision:** `cc41cc610f2d88fc890425da27d922529adfbbd0`
- **Source:** `li2017dailydialog/daily_dialog`, revision `refs/convert/parquet`, split `train`
- **Configuration:** `random_seed: 1337`, `min_turn_count: 10`, `max_words_per_message: 500`, `group_size_range: [2, 3]`
- **Expected SHA-256:** `1fb8645d784b0a1c8816c471a41c66e8d768ec0530a3fad0fbcef8f1b6e2204e`

Before solution execution, the validator removes every `source_conversation_id` from the solution input and retains those labels separately as ground truth. Message text, order, and `person_id` remain unchanged.

The initial profile registers one dataset, so VM5 currently checks execution across that dataset only. Additional datasets must be added through a validation-spec and profile revision before they contribute to VM5.

Registered profiles are stored as `config/profiles/<name>.yaml`. Profile names must be safe registry names (alphanumeric names with optional internal `.`, `_`, or `-`, but no path components, absolute paths, or `..`), and unknown names are rejected uniformly by full, partial, schema, and HTTP paths. Every registered full profile is validated against `PROFILE_SCHEMA` when loaded, not only partial configurations. Full-validation settings must mirror this section. Each profile explicitly declares `solution.allowed_repositories`; the default contains only `https://github.com/anton-pershin/message-disentaglement`. Partial validation starts from a registered profile and uses a complete modified configuration; it may change the execution population, thresholds, or other settings except `solution.allowed_repositories`, which must exactly equal the registered base value. Its results remain diagnostic and retain the base profile and complete modified configuration.

### 5. Overall validation service design

#### 5.1 High-level design
The validator first requires an exact match between the requested repository and the selected profile's `solution.allowed_repositories`, rejecting every other repository before cloning. It then clones the trusted solution repository, checks out the exact commit, prepares its declared Python environment, and invokes this command from the checkout root:

```bash
python disentangle.py input_jsonl=<label-free-input-path> output_json=<prediction-path> [solution_overrides]
```

The validator reserves `input_jsonl` and `output_json`; `solution_overrides` must not replace them. The solution must produce one JSONL record per input thread, retaining thread and message order:

```json
{"messages":[{"text":"...","person_id":"...","predicted_conversation_id":"..."}]}
```

Every message must have exactly one non-empty string `predicted_conversation_id`. Ground-truth labels must not appear in the solution input.

```mermaid
flowchart LR
  O["Validation orchestrator"]
  P["Producer<br/>Profile loader and run initializer"]
  D["Transformer<br/>Dataset preparation"]
  S["Transformer<br/>Solution execution"]
  E["Transformer<br/>Metric and criterion evaluator"]
  C["Consumer<br/>Run recorder and response builder"]

  O -->|"configuration pipe"| P
  O -->|"configuration pipe"| D
  O -->|"configuration pipe"| S
  O -->|"configuration pipe"| E
  O -->|"configuration pipe"| C
  P -->|"validation-context pipe"| D
  D -->|"label-free thread pipe"| S
  S -->|"prediction pipe"| E
  D -->|"ground-truth pipe<br/>Validator only"| E
  E -->|"evaluation pipe"| C
  C -->|"result pipe"| O
```

The producer loads the registered or modified profile, validates its configuration, and creates the run record. Dataset preparation verifies the registered dataset and separates ground truth from label-free solution input. The evaluator computes VM1–VM10 and the in-scope acceptance criteria. The consumer persists run evidence and returns the response.

Dataset generation occurs only on a cache miss. The immutable dataset cache is keyed by source identity and revision, generator repository and revision, complete generation configuration, and expected SHA-256. A cache miss generates and verifies the dataset once; later runs verify and reuse the cached dataset. Execution-population selection occurs after the complete dataset is loaded from the cache and does not change the cache key.

Each dataset entry in a profile has an `execution_population` configuration:

```yaml
datasets:
  - name: daily_dialog_train_seed1337
    execution_population:
      mode: all
```

The modes are:
- `all`: execute every cached thread. No other population fields are allowed.
- `first_n`: execute a deterministic prefix and require a positive `thread_count` no greater than the dataset size.
- `sample`: execute a seeded random subset and require a positive `thread_count` no greater than the dataset size and an explicit `random_seed`.

For example, partial validation can select a deterministic 100-thread prefix:

```yaml
datasets:
  - name: daily_dialog_train_seed1337
    execution_population:
      mode: first_n
      thread_count: 100
```

The full-validation CLI is:

```bash
python validation_cli.py repo=<clonable-solution-repo> commit=<commit-hash> output_json=<output-path> solution_overrides="<whitespace-separated-arguments>" profile=default
```

`solution_overrides` is optional and defaults to an empty string. Full validation uses the selected registered profile unchanged and rejects unregistered configurations.

The partial-validation CLI is:

```bash
python validation_cli_partial.py repo=<clonable-solution-repo> commit=<commit-hash> output_json=<output-path> solution_overrides="<whitespace-separated-arguments>" profile=default partial_config=<complete-modified-profile-path>
```

`partial_config` is required and contains a complete modified copy of the base profile, not a patch. The service validates it against the base profile's JSON Schema, rejecting unknown fields and invalid values. Partial validation may modify datasets, execution populations, acceptance criteria in scope, thresholds, and other settings exposed by the profile schema, except that `solution.allowed_repositories` cannot change. It does not modify the registered base profile, profile schema, or solution constitution. Partial results are diagnostic only, retain the base profile and complete modified configuration, and can never certify acceptance. Criteria outside the partial scope are not reported, but their requirements remain in the solution's full acceptance contract.

The HTTP service is started with:

```bash
python validation_service.py port=<port> profile=default
```

The HTTP listener binds to `127.0.0.1` by default. It exposes:
- `GET /profiles/{profile}/configuration` — returns `{"profile": "<registered profile name>", "schema": <JSON Schema>, "configuration": <complete current profile configuration>}` without exposing secrets.
- `POST /validate` — accepts `{"repo": "<clonable link>", "commit": "<commit hash>", "solution_overrides": "<optional whitespace-separated arguments>"}` and performs full validation using the service's active registered profile.
- `POST /validate_partial` — accepts the same fields plus required `"configuration": <complete modified copy>` and optional `"profile": "<registered base profile name>"`; if omitted, the active profile is used. It performs diagnostic partial validation.

Every run response contains `run_id`, `artifacts_location`, `profile`, and `validation_scope`, followed by every in-scope acceptance criterion:

```json
{
  "run_id": "<unique-run-id>",
  "artifacts_location": "<run-directory-path-or-uri>",
  "profile": "default",
  "validation_scope": "full",
  "AC1": {
    "status": "accepted",
    "metrics_status": {
      "VM1": {
        "computation_status": "computed",
        "acceptance_status": "accepted",
        "computed_value": true,
        "expected_value_or_threshold": true,
        "error_message": null
      }
    }
  }
}
```

Each metric has `computation_status: computed | failed_to_compute`. A computed metric has `acceptance_status: accepted | rejected`; a failed metric has `acceptance_status: null` and a descriptive `error_message`.

Criterion status is:
- **accepted:** every criterion metric is accepted.
- **valid:** every criterion metric is computed, but at least one is rejected.
- **invalid:** at least one criterion metric failed to compute, or AC1/AC2 quality alignment could not be computed as specified in Section 2.

Only unchanged registered-profile full-validation results can certify acceptance.

Every execution creates a unique run ID and a new run directory. The directory contains:
- `run.json` — created immediately with status `running` and updated as the run progresses.
- `result.json` — the complete response for every completed run.
- Retained inputs, predictions, metric details, logs, and other artifacts referenced by `run.json`.

`run.json` records:
- Run ID and run directory.
- Solution repository and requested and verified commits.
- Validator source revision and any uncommitted validator diff.
- Validation scope, base profile, and complete resolved configuration.
- Runtime, platform, and dependency versions.
- Run status: `running`, `completed`, `failed`, or `aborted`.
- Artifact locations.

Later runs must never modify earlier terminal-run evidence. Errors after run creation must report the same run ID and `artifacts_location`. Run metadata and retained evidence must not expose secrets.

This service establishes a trusted-repository boundary, not a sandbox. It is not a multi-tenant or untrusted-code execution service: solution code and dependency preparation execute with the validator host user's permissions, and operators must trust both the registered repositories and requesters. Candidate execution and dependency preparation inherit only `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, and `TZ` when present. All other inherited variables, including credentials, application secrets, cache roots, and run roots, are excluded; validator-controlled negative-scenario variables are added explicitly. Local execution remains supported when the exact local repository is deliberately present in a test or registered profile allowlist.

Credential redaction is recursive for retained mappings and applies to text in logs, validator diffs, errors, commands, and solution overrides. It covers sensitive mapping keys, `client_secret`, `token`, `password`, API keys and authorization assignments using `=` or `:` with optional whitespace, authorization/Bearer schemes, JSON-style credential fields, and URL user information.

#### 5.2 Core components
- **Validation orchestrator.** The shared entry-point coordinator. It resolves the requested validation scope, constructs the pipeline, invokes its filters in order, and returns the consumer's result. It contains no dataset, metric, or acceptance-criterion logic.
- **CLI entry points.** `validation_cli.py` performs full validation; `validation_cli_partial.py` requires a complete modified profile and performs partial validation. Both delegate to the orchestrator and write the returned response to `output_json`.
- **HTTP service.** `validation_service.py` exposes the profile-configuration, full-validation, and partial-validation endpoints. It validates request payloads and delegates validation runs to the orchestrator.
- **Profile-and-run producer.** Loads the requested registered profile and its JSON Schema. Full validation uses the profile unchanged; partial validation validates the complete modified copy. The producer creates the unique run ID and directory, initializes `run.json`, captures validator and runtime metadata, and emits the validation context.
- **Dataset-preparation transformer.** Resolves each dataset through the immutable cache, generating and verifying it only on a cache miss. It selects the configured execution population from the cached threads, removes `source_conversation_id` from solution inputs, and emits separate label-free-thread and ground-truth streams.
- **Solution-execution transformer.** Creates an isolated solution checkout, verifies the requested commit, prepares the declared environment, and invokes `disentangle.py`. It reserves validator-owned input and output arguments, parses prediction JSONL, and executes the profile-defined negative scenarios needed for VM10. It returns predictions and structured execution observations rather than silently suppressing failures.
- **Metric-and-criterion evaluator.** Computes VM1–VM10 from execution observations, predictions, and retained ground truth. It resolves active thresholds, computes metric acceptance statuses, derives each in-scope criterion's `accepted`, `valid`, or `invalid` status, and retains metric-level error details.
- **Run recorder and response-builder consumer.** Persists predictions, metric details, logs, and other artifacts; updates `run.json`; writes `result.json` for completed runs; and builds the CLI or HTTP response. It ensures that every execution uses a new run directory and that terminal-run evidence remains unchanged.

Pipes:
- **Configuration pipe.** Delivers resolved, read-only configuration from the orchestrator to each filter.
- **Validation-context pipe.** Transfers the resolved profile, run identity, dataset definitions, and execution settings from the producer to dataset preparation.
- **Label-free thread pipe.** Transfers selected input threads without ground-truth labels from dataset preparation to solution execution.
- **Ground-truth pipe.** Transfers retained conversation memberships directly from dataset preparation to the evaluator, bypassing solution execution.
- **Prediction pipe.** Transfers parsed predictions and execution observations from solution execution to the evaluator.
- **Evaluation pipe.** Transfers metric and criterion outcomes from the evaluator to the run recorder.
- **Result pipe.** Returns the run ID, artifacts location, profile, scope, and validation response from the consumer to the orchestrator.
