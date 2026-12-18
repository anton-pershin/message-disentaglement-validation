## Terminology

### General

| Term | Definition |
|------|------------|
| Interleaved message thread | An ordered sequence of messages from multiple source conversations, merged while preserving each source conversation's relative message order. |
| Source conversation | The original conversation to which a message belongs. |
| Ground-truth conversation membership | The correct mapping from each message to its source conversation, retained by the validator and excluded from solution inputs. |
| Label-free input thread | An interleaved message thread containing message text and artificial person IDs without ground-truth conversation membership. |
| Predicted conversation ID | A solution-generated label identifying a predicted conversation within one thread. Equal IDs denote the same predicted conversation, but ID strings need not match ground-truth labels. |
| Prediction | A thread's messages together with their predicted conversation IDs, preserving input thread order, message order, message content, and stable alignment. |
| Validation metric | A numeric or boolean measurement of how well a solution satisfies a requirement. |
| Acceptance criterion | A condition on one or more validation metrics that determines whether a solution satisfies part of its acceptance contract. |
| Registered full-validation profile | A named configuration stored under `config/profiles/` that defines the datasets, execution population, acceptance criteria, thresholds, and other settings for full validation. |
| Full validation | Execution using a registered profile unchanged. Only a completed full-validation run can certify acceptance. |
| Partial validation | Diagnostic execution using a complete, schema-valid modified copy of a registered profile. It cannot certify acceptance. |
| Execution population | The threads selected for execution from a cached dataset through the `all`, `first_n`, or `sample` mode. |
| Immutable dataset cache | Reusable dataset storage keyed by source, generator revision, generation configuration, and expected SHA-256. Datasets are generated only on cache misses. |
| Validation run | One execution of full or partial validation, identified by a unique run ID and a new run directory. |
| Criterion status | `accepted` when every criterion metric is accepted; `valid` when every metric is computed but at least one is rejected; `invalid` when at least one metric fails to compute. |
| Run record | The evidence for a validation run, including `run.json`, `result.json` for completed runs, and retained artifacts. |

### Pipeline components

| Term | Definition |
|------|------------|
| Validation orchestrator | The coordinator that constructs and runs the validation pipeline without implementing dataset, metric, or acceptance-criterion logic. |
| Validation entry points | The full and partial CLI scripts and the HTTP service that accept requests and delegate them to the orchestrator. |
| Profile-and-run producer | The source filter that resolves and validates the profile, initializes the run record, and emits the validation context. |
| Dataset-preparation transformer | The filter that resolves cached datasets, selects execution populations, removes ground truth from solution inputs, and emits separate label-free and ground-truth streams. |
| Solution-execution transformer | The filter that checks out the exact solution commit, invokes the solution, parses predictions, and returns execution observations. |
| Metric-and-criterion evaluator | The filter that computes validation metrics, applies thresholds, and derives criterion statuses. |
| Run recorder and response-builder consumer | The terminal filter that persists run evidence and builds the CLI or HTTP response. |

### Pipes

| Term | Definition |
|------|------------|
| Configuration pipe | Delivers resolved, read-only configuration from the orchestrator to each filter. |
| Validation-context pipe | Transfers the resolved profile, run identity, dataset definitions, and execution settings to dataset preparation. |
| Label-free thread pipe | Transfers selected input threads without ground-truth labels to solution execution. |
| Ground-truth pipe | Transfers retained conversation memberships directly to the evaluator, bypassing solution execution. |
| Prediction pipe | Transfers parsed predictions and execution observations to the evaluator. |
| Evaluation pipe | Transfers metric and criterion outcomes to the run recorder. |
| Result pipe | Returns the run ID, artifacts location, profile, scope, and validation response to the orchestrator. |
