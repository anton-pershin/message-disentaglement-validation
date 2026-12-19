## 01 Validation service

### 1. Executive summary

#### 1.1 Spec description
Implement the initial validation service defined by the validation spec. Support the registered `default` profile, immutable dataset caching, execution-population selection, exact solution checkout and execution, VM1–VM10, AC1–AC6, full and partial CLI entry points, and the HTTP service. Persist unique run records and completed `result.json` responses without exposing secrets. The service must execute the baseline solution end to end and produce a full-validation result with no invalid criterion.

#### 1.2 Spec motivation
Developing the validator alongside the baseline tests the shared contract immediately and provides reproducible feedback for later solution improvements. The combined result establishes a working end-to-end foundation before any complex disentanglement method is introduced.

#### 1.3 Implementation repos
- `https://github.com/anton-pershin/message-disentaglement-validation` — the only implementation repo.

### 2. Requirement analysis

#### 2.1 Functional requirements
- **FR1 — Registered profiles and schemas.** Load registered profiles from `config/profiles/<name>.yaml` and expose each profile's complete current configuration and machine-readable JSON Schema. Centrally reject unsafe names (including path separators, absolute paths, and `..`) and unknown names for full, partial, schema, and HTTP paths. Validate registered full profiles as well as partial configurations against `PROFILE_SCHEMA`. The `default` profile shall mirror the validation spec: all AC1–AC6, default thresholds, the exact registered dataset recipe, `execution_population.mode: all`, and only the canonical solution repository in `solution.allowed_repositories`. Full validation shall use a registered profile unchanged and reject unregistered configurations.
- **FR2 — Partial configurations.** Accept only a complete modified copy of a registered base profile. Validate it against the base profile's JSON Schema, reject unknown fields and invalid values, and retain the base profile and complete resolved modified configuration. Permit changes to datasets, execution populations, in-scope acceptance criteria, thresholds, and other schema-defined settings except `solution.allowed_repositories`, which must remain exactly equal to the registered base value. Never certify acceptance from partial validation.
- **FR3 — Dataset generation and immutable cache.** Generate or verify `daily_dialog_train_seed1337` using the exact generator revision, source revision, split, configuration, and expected SHA-256 from the validation spec. Key the immutable cache by source identity and revision, generator repository and revision, complete generation configuration, and expected SHA-256. Generate only on a cache miss; verify cached bytes before reuse. Do not include execution-population settings in the cache key.
- **FR4 — Execution population and label separation.** For each dataset support `all`, `first_n`, and `sample`. `all` selects every thread; `first_n` requires a positive `thread_count` no greater than the dataset size; `sample` additionally requires an explicit `random_seed`. Select from the complete cached dataset. Remove every `source_conversation_id` from solution input while retaining exact ground-truth alignment for evaluation.
- **FR5 — Solution execution.** Require an exact `solution.allowed_repositories` match and reject every other repository before cloning. Clone the trusted solution repository, verify the exact requested commit, prepare its declared Python environment, and run `python disentangle.py input_jsonl=<path> output_json=<path> [solution_overrides]` from the checkout root. Reserve `input_jsonl` and `output_json` against replacement by overrides. Scrub inherited candidate and dependency-preparation environments to the validation spec's minimal system allowlist. Execute the profile-defined invalid-configuration, malformed-input, and applicable unavailable-external-API scenarios needed for VM10; mark timeouts explicitly.
- **FR6 — Prediction parsing and validation.** Parse UTF-8 prediction JSONL and validate one record per selected thread, stable thread and message positions, preserved `text` and `person_id`, and exactly one non-empty string `predicted_conversation_id` per message. Require exact counts and positional alignment before computing VM6–VM9; never compute quality by zipping reordered or otherwise misaligned records. Retain predictions and structured execution observations even when they cause rejected or failed metrics.
- **FR7 — Validation metrics.** Compute VM1–VM10 using the definitions in the validation spec. Pairwise precision, recall, and F1 shall be macro averages over selected threads, use unordered same-conversation pairs, and implement the documented degenerate-case rules. Exact thread recovery shall ignore conversation-ID renaming. Quality misalignment shall make VM6–VM9 fail to compute and AC1/AC2 invalid while VM2–VM4 may remain diagnostic. VM10 shall reject empty applicable sets, timeouts, and missing/zero return codes.
- **FR8 — Acceptance criteria and statuses.** Compute AC1–AC6 using profile-resolved thresholds. For every in-scope criterion report every required metric's computation status, acceptance status, computed value, expected value or threshold, and error message. Derive criterion status as `accepted`, `valid`, or `invalid` according to the validation spec.
- **FR9 — CLI entry points.** Provide root-level `validation_cli.py` for full validation and `validation_cli_partial.py` for partial validation with the exact arguments in the validation spec. Both shall write the complete response to `output_json` and return a non-zero exit status for request or validator-infrastructure failures.
- **FR10 — HTTP service.** Provide root-level `validation_service.py` with configurable `port` and active `profile`, bound to `127.0.0.1` by default. Implement `GET /profiles/{profile}/configuration`, `POST /validate`, and `POST /validate_partial` with the exact payloads and responses in the validation spec. Reject malformed requests without creating a successful run result.
- **FR11 — Run evidence.** Create a unique run ID and run directory for every execution. Initialize `run.json` immediately, update it during execution, and write `result.json` for every completed run. Record requested and verified solution commits, validator revision and uncommitted diff, scope, base profile, complete resolved configuration, runtime, platform, dependency versions, run status, and artifact locations. Preserve terminal-run evidence from later runs and include run ID and artifacts location in post-creation errors.
- **FR12 — Baseline integration.** Execute the baseline solution revision through the registered `default` profile. Produce a completed full-validation result in which every in-scope metric is computed and no criterion is `invalid`; the quality thresholds need not be accepted.

#### 2.2 Non-functional requirements
- **NFR1 — Ground-truth isolation.** Ground-truth labels shall be available only to dataset preparation, evaluation, and retained validation evidence. They shall never appear in solution input, solution arguments, or solution environment variables.
- **NFR2 — Security and secret handling.** Establish a trusted-repository boundary through explicit `solution.allowed_repositories`; do not claim or imply a sandbox, multi-tenant isolation, or safety for untrusted code. Use isolated solution checkouts and run directories and reject attempts to override validator-owned paths. Recursively redact common credential assignments, authorization/Bearer values, URL credentials, and sensitive keys from profiles, schemas, logs, diffs, run metadata, responses, overrides, and retained artifacts.
- **NFR3 — Failure containment and observability.** Convert expected solution failures into structured execution observations and metric outcomes. Mark validator-infrastructure failures explicitly without overwriting evidence. Use standard Python logging with sensitive values redacted.
- **NFR4 — Testability.** Separate profile loading, caching, dataset preparation, solution execution, prediction parsing, metric evaluation, response building, and entry points. Automated tests shall use temporary directories, local fixture repositories, test doubles, and test HTTP clients; live dataset generation and the complete baseline run belong to explicit integration checks.
- **NFR5 — Reproducible evidence.** Full validation with identical registered configuration and identical solution and validator revisions shall retain enough evidence to reproduce metric computation, independently of external LLM response determinism.

### 3. Acceptance criteria
- **AC1 — Profile and schema behavior.** Tests shall verify the exact `default` profile, safe/registered profile-name enforcement, full-profile schema validation, complete partial configuration validation, repository-allowlist immutability, rejection of unknown fields and invalid population settings, threshold resolution, and schema/configuration responses without secrets.
- **AC2 — Dataset cache and population.** Tests with a generator test double shall prove one generation call on a cold cache, no generation call on a warm cache, SHA-256 verification, cache-key isolation, and correct `all`, `first_n`, and seeded `sample` selection. Tests shall verify that population changes do not regenerate the dataset and that ground truth is removed only from solution input.
- **AC3 — Solution runner contract.** Tests with a local fixture repository shall verify trusted-repository rejection before checkout, explicitly allowed local execution, exact commit checkout, minimal environment inheritance for candidates and dependency preparation, command arguments, reserved-path rejection, prediction parsing, timeout markers, disabled negative scenarios, and structured invalid-configuration and malformed-input observations. An external-service test double shall cover unavailable-API reporting when applicable.
- **AC4 — Metric correctness.** Fixture tests shall cover VM1–VM10, macro pairwise precision/recall/F1, exact recovery under label renaming, reordered predictions, equal-cardinality duplicate/missing predictions, missing and duplicate threads or messages, empty/disabled and timed-out negative scenarios, and every documented degenerate pair case. Known examples shall produce exact expected values.
- **AC5 — Criterion and response correctness.** Tests shall cover every AC1–AC6 condition, threshold resolution, all three criterion statuses, metric failure statuses, in-scope-only reporting, and the complete response JSON format.
- **AC6 — CLI and HTTP interfaces.** Tests shall invoke both CLI entry points and all HTTP endpoints with valid and invalid requests. They shall verify full versus partial behavior, `output_json`, profile configuration retrieval, loopback-only default binding, HTTP payload validation, and response identity fields.
- **AC7 — Run evidence and immutability.** Tests shall verify unique run IDs and directories, initial and terminal `run.json`, completed `result.json`, exact revision and configuration metadata, artifact retention, post-creation error identifiers, and that later runs cannot modify earlier evidence. Secret-scanning fixtures shall verify redaction.
- **AC8 — Real baseline full validation.** Run the actual baseline solution revision against the registered `default` profile. The run shall complete with all VM1–VM10 computed, no invalid criterion, retained predictions, and a valid completed `result.json`. Quality thresholds need not pass. Record the run ID, solution commit, run status, and artifacts location in the solution management repo's validation history when the implementation is integrated through the SDD workflow.
- **AC9 — Automated quality checks.** The complete pytest suite shall pass. Black, isort, pylint, and mypy shall pass for the validation package and all entry points.

### 4. High-level solution design
This spec creates the complete validation pipeline from the validation spec. Highlighted components are new.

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

  style O fill:#fff2cc,stroke:#d6b656
  style P fill:#fff2cc,stroke:#d6b656
  style D fill:#fff2cc,stroke:#d6b656
  style S fill:#fff2cc,stroke:#d6b656
  style E fill:#fff2cc,stroke:#d6b656
  style C fill:#fff2cc,stroke:#d6b656
```

Dataset caching and population selection are separate concerns:

```mermaid
flowchart TD
  A["Registered dataset recipe"] --> B["Compute immutable cache key"]
  B --> C{"Verified cache entry exists?"}
  C -->|"yes"| D["Reuse cached complete dataset"]
  C -->|"no"| E["Generate once and verify SHA-256"]
  E --> F["Store immutable cache entry"]
  F --> D
  D --> G["Apply execution_population"]
  G --> H["Remove source_conversation_id for solution"]
  G --> I["Retain aligned ground truth for evaluator"]

  style B fill:#fff2cc,stroke:#d6b656
  style C fill:#fff2cc,stroke:#d6b656
  style D fill:#fff2cc,stroke:#d6b656
  style E fill:#fff2cc,stroke:#d6b656
  style F fill:#fff2cc,stroke:#d6b656
  style G fill:#fff2cc,stroke:#d6b656
  style H fill:#fff2cc,stroke:#d6b656
  style I fill:#fff2cc,stroke:#d6b656
```

Run evidence follows this lifecycle:

```mermaid
flowchart LR
  A["Create run ID and directory"] --> B["run.json: running"]
  B --> C["Retain execution artifacts"]
  C --> D{"Run outcome"}
  D -->|"completed"| E["Write result.json and completed run.json"]
  D -->|"failed / aborted"| F["Record terminal failure state and error identifiers"]
  E --> G["Immutable evidence"]
  F --> G

  style A fill:#fff2cc,stroke:#d6b656
  style B fill:#fff2cc,stroke:#d6b656
  style C fill:#fff2cc,stroke:#d6b656
  style D fill:#fff2cc,stroke:#d6b656
  style E fill:#fff2cc,stroke:#d6b656
  style F fill:#fff2cc,stroke:#d6b656
  style G fill:#fff2cc,stroke:#d6b656
```

Implementation layout:
- `validation_cli.py`, `validation_cli_partial.py`, and `validation_service.py` — thin full, partial, and HTTP entry points.
- `config/profiles/default.yaml` — the registered full-validation profile mirroring the validation spec.
- `message_disentaglement_validation/profiles.py` — profile loading, JSON Schema exposure, and partial-configuration validation.
- `message_disentaglement_validation/datasets.py` — dataset recipes, immutable caching, population selection, and label separation.
- `message_disentaglement_validation/solution_runner.py` — isolated checkout, exact revision verification, solution invocation, and negative scenarios.
- `message_disentaglement_validation/metrics.py` — prediction alignment, VM1–VM10, and acceptance-criterion evaluation.
- `message_disentaglement_validation/runs.py` — run metadata, artifact persistence, response building, and evidence immutability.
- `message_disentaglement_validation/engine.py` — the validation orchestrator shared by all entry points.
- `tests/` — unit, interface, fixture-repository, cache, evidence, and integration tests.

The orchestrator contains no metric or dataset rules. Filters communicate only through explicit unidirectional pipes, and ground truth never passes through solution execution.
