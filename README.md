# message-disentaglement-validation

Validation service for message-disentanglement implementations. It prepares registered datasets without exposing ground-truth labels to the solution, executes an exact solution revision, computes VM1–VM10 and AC1–AC6, and retains immutable run evidence.

## Requirements

- Python 3.12+
- Git
- Dependencies in `requirements.txt`

Install dependencies in the environment used to run the service:

```bash
python3 -m pip install -r requirements.txt
```

The registered generator (`slam-datagen`) uses Hydra and Hugging Face `datasets`; a cold cache requires those dependencies and access to the registered source and generator repositories. Warm cache entries are verified byte-for-byte before reuse.

## Full validation

```bash
python3 validation_cli.py \
  repo=<clonable-solution-repo> \
  commit=<full-commit-hash> \
  output_json=<output-path> \
  solution_overrides="<optional whitespace-separated arguments>" \
  profile=default
```

`solution_overrides` and `profile` are optional. Full validation always uses the registered profile unchanged. The solution is invoked from an isolated checkout as:

```bash
python disentangle.py input_jsonl=<label-free-path> output_json=<prediction-path> [solution_overrides]
```

`input_jsonl`, `output_json`, and ground-truth label arguments are reserved and cannot be overridden.

The requested `repo` must exactly match an entry in the selected profile's `solution.allowed_repositories`. The registered default permits only `https://github.com/anton-pershin/message-disentaglement`; every other repository is rejected before checkout. Local fixture execution is supported only when that local repository is explicitly registered in a test profile's allowlist.

## Partial validation

Copy the complete registered configuration, modify it, and pass the copy:

```bash
cp config/profiles/default.yaml /tmp/partial.yaml
# Edit /tmp/partial.yaml, for example execution_population or thresholds.
python3 validation_cli_partial.py \
  repo=<clonable-solution-repo> \
  commit=<full-commit-hash> \
  output_json=<output-path> \
  partial_config=/tmp/partial.yaml \
  profile=default
```

Partial configuration is a complete profile, not a patch. Unknown fields and invalid population settings are rejected. `solution.allowed_repositories` is immutable during partial validation: it must exactly equal the registered base profile's value. Partial results are diagnostic and cannot certify acceptance. Criteria marked `in_scope: false` are omitted from the response but remain in the full acceptance contract.

Population examples:

```yaml
execution_population:
  mode: first_n
  thread_count: 100
```

```yaml
execution_population:
  mode: sample
  thread_count: 100
  random_seed: 42
```

Population selection occurs after immutable dataset caching and does not change the cache key.

## Trust boundary

This is a trusted-repository validation service, not a sandbox and not a multi-tenant or untrusted-code execution service. Solution code and dependency installation run with the validator host user's permissions; the repository allowlist does not make malicious code safe. Run the service only for repositories and operators you trust.

Candidate execution and dependency preparation inherit only the non-secret system variables `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, and `TZ` when present. API keys, tokens, passwords, unrelated application variables, and cache/run-root variables are not inherited. Validator-controlled variables for negative scenarios are added explicitly.

## HTTP service

```bash
python3 validation_service.py port=8000 profile=default
```

The listener binds to `127.0.0.1` by default. Do not expose it as a shared or multi-tenant endpoint.

Endpoints:

- `GET /profiles/{profile}/configuration`
- `POST /validate` with `{"repo":"...","commit":"...","solution_overrides":"..."}`
- `POST /validate_partial` with the same fields plus `"configuration": <complete modified profile>` and optional `"profile"`

Example:

```bash
curl -s http://localhost:8000/profiles/default/configuration
curl -s -X POST http://localhost:8000/validate \
  -H 'Content-Type: application/json' \
  -d '{"repo":"https://github.com/anton-pershin/message-disentaglement","commit":"<full-commit-hash>"}'
```

Every run response includes `run_id`, `artifacts_location`, `profile`, `validation_scope`, and each in-scope criterion. Each criterion reports metric computation status, acceptance status, value, threshold, and error message.

VM6–VM9 fail to compute unless prediction and ground-truth thread/message counts match and every position preserves `text` and `person_id`; reordered or equal-cardinality duplicate/missing predictions are invalid. VM2–VM4 remain diagnostic, but such alignment failures make AC1 and AC2 invalid. VM10 requires at least one applicable negative scenario and requires each to finish promptly with `timed_out: false`, a non-null non-zero return code, an unsuccessful status, a descriptive error, and no prediction output. Disabled or inapplicable scenarios cannot make VM10 pass by themselves.

## Run evidence and storage

Each execution creates a unique directory under `runs/` containing:

- `run.json` (`running`, then `completed`, `failed`, or `aborted`)
- `result.json` for completed runs
- `metrics.json` and `evaluation.json`
- Label-free inputs, retained predictions, ground truth restricted to validator evidence, execution observations, and logs

Terminal run evidence cannot be updated by later runs. Metadata captures requested and verified solution revisions, validator revision and uncommitted diff, resolved configuration, runtime, dependencies, and artifact paths. Common credential forms are redacted from metadata, commands, logs, responses, and errors.

Storage locations can be redirected with:

- `VALIDATION_PROFILES_PATH`
- `VALIDATION_CACHE_ROOT`
- `VALIDATION_WORK_ROOT`
- `VALIDATION_RUNS_ROOT`

## Verification

```bash
/usr/bin/python3 -m unittest discover -s tests -v
/usr/bin/python3 -m compileall -q message_disentaglement_validation \
  validation_cli.py validation_cli_partial.py validation_service.py tests
```

Tests use temporary directories, local fixture Git repositories, generator test doubles, and real HTTP clients. They do not generate the registered live dataset or run the full baseline integration. Development tool declarations for the spec's optional pytest/formatting/static-analysis checks are in `requirements_dev.txt`.
