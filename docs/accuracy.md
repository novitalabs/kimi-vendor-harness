# Vendor verification and accuracy entries

`kimi-harness` records the checkout, launch settings, transport observations and
native pytest summary. Accuracy and benchmark scores belong to the external
suite. An engineering wire plan never starts one of these jobs.

## The vendor's own suites

Use a separate, clean checkout per baseline with materialized LFS data. Use
an interpreter synced to that checkout's lock. Both revisions share the same
lock digest. The [reviewed manifest](../sources/provenance.yaml) pins the
complete fixture tree as a SHA-256 of the sorted path-to-content-hash map
and each suite's sorted pytest node IDs. These include skip and offline nodes.

| Selection | Regression `2839935` | Certification candidate `cbea4c2` | Sheet |
|---|---:|---:|---|
| `params` | 19 | 19 | 19 passed |
| `k3-features` | 122 | 120 | 112 passed, 8 skipped |
| `prompt-tokens` | 220 | 75 | 75 passed |
| `tool-call-json-schema` | 548 | 490 | 490 passed |
| `toolcall-reject-cases` | 3 | 3 | No independent row |
| `k3-features --focus thinking` | 16 | 16 | Subset of K3, 4 skipped |

The four sheet totals agree with the public test tree at
[`cbea4c2`](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/commit/cbea4c25fcaab42dc7acec65a54e89f831be481d).
Several revisions share this tree. Vendor confirmation is outstanding.
Keep the [regression revision](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/commit/28399351e21dfb5ed94d509c7fb1874b1fea7d20)
separate. Neither currently certifies a sheet row.

```bash
kimi-harness suite list --baseline certification
kimi-harness suite run --baseline regression --suite params \
  --checkout "$KVV_CHECKOUT" --service-access "$ACCESS" --python "$KVV_PYTHON"
kimi-harness suite run --baseline certification --suite k3-features --focus thinking \
  --checkout "$KVV_CANDIDATE" --service-access "$ACCESS" --python "$KVV_PYTHON" --collect-only
```

A preview returns the proposed invocation without loading vendor Python. An
explicit `--collect-only` calls pytest collection on a trusted checkout with
the bound target, fixed environment and zero model calls. It requires a clean,
pinned tree. Execution repeats the check before supplying the credential via
`KIMI_API_KEY`. Use a separately approved invocation and volume. Remove
`--collect-only` and add `--execute --out "$SUITE_REPORT"` only for that run.
Use the full Kimi dialect for verified results. Custom service headers cannot
be forwarded by the native client. Edited selection flags and endpoint-only
diagnostics cannot establish a full suite pass.

### Request and response checks

- **Parameters.** `suite list` and `suite run` expose `parameter_matrix`. The
  [native Params tests](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/blob/28399351e21dfb5ed94d509c7fb1874b1fea7d20/tests/params/test_params.py)
  construct 31 calls on the nominal path. Both modes exercise omitted
  controls, seven accepted values and seven rejected values. Disabled
  temperature 0.6 occurs three times. The remaining request checks a
  128-character function name. The HTTP review requires 200 or 400 on the
  appropriate probes. It records `http.parameters` with duplicates preserved.
  Other 4xx responses cannot count as the expected parameter rejection.
  Logically, an exception inside a negative native test can leave pytest green.
  Preserve its exact count and check the separate transport evidence.
- **Thinking.** The focused invocation selects the vendor's unmodified
  [effort test file](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/blob/28399351e21dfb5ed94d509c7fb1874b1fea7d20/tests/k3_features/test_thinking_effort.py).
  It covers stream and nonstream, omission, fallback, low versus max and
  conflicting efforts. Active comparisons use up to 32,768 tokens, self-reports
  up to 256, and native flaky markers. The nominal simulated path has 24 calls.
  It cannot prove gateway rewriting or replace [engine evidence](thinking-verification.md).
- **Prompt tokens.** Regression includes 72 endpoint nodes, 144 mocks and
  four tolerance checks. The candidate includes 71 endpoint nodes and four
  tolerance checks. The Kimi tolerance is inclusive from the expected count
  through expected plus three. `breakdown.endpoint` counts non-local nodes,
  including any skips. `--endpoint-only` removes the known offline cases.
- **Schema and rejection.** The Schema driver uses four workers, thinking,
  three reruns and a two-second rerun delay. It writes temporary output
  outside the verifier tree. The three rejection fixtures run separately.
  K3 features follow the README's serial invocation. Upstream
  [run_eval.sh](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/blob/28399351e21dfb5ed94d509c7fb1874b1fea7d20/run_eval.sh)
  also provides a parallel K3 recipe. Select `--k3-workers 5` explicitly
  to use its worker count on the full K3 suite. The invocation digest
  distinguishes this from the default serial run.

### Reproducibility and report interpretation

The launcher fixes `KVV_TOKEN_PARAM=max_tokens`,
`ENABLE_THINKING_EFFORT=true`, `WALLE_MAX_TOKENS=2048`,
`WALLE_SELECTION=all` and the checkout-local validator directory. It
disables automatic third-party plugin loading, loads the declared pytest
plugins and ignores inherited pytest options. The observer records response
status counts and package versions across workers. It inspects only Params
request controls for matrix labels. Never use it to estimate future costs.
It does not store headers, messages, tool names or model responses.
A transport exception or a service fault such as a 5xx remains visible even
when retried. `endpoint_requests` is always null. KVV owns actual traffic.

- `pytest_status`, `counts` and `exit_code` preserve the upstream outcome.
- `baseline_match` compares the pinned number of passed and skipped nodes.
  `comparable` and `match` separately compare the sheet total and tally.
  A different population has null `match`. A supplemental suite has no sheet tally.
- `status` describes the chosen run. For a native pass inspect `provenance`,
  `http` and the independent [relay rules](agent-use.md#official-suite-results).
  A service fault or unresolved parameter matrix blocks promotion.
  A result cannot be transferred between targets, versions or test selections.
- KVV's SDK and pytest retry behavior has its own cost. Nominal requests,
  collected nodes, retries and output-token estimates have different units.

## Accuracy jobs

`items entry` prints preview JSON. It never runs an external command.
Use the checkout selected with `--baseline`. Supply the declared absolute
paths and map the chosen credential to the named environment variable before
an authorized external invocation. Keep generated outputs outside the checkout.

```bash
kimi-harness items entry --service-access "$ACCESS" \
  --item 精度验收-ocrbench_thinking_effort-high \
  --item 精度验收-toolcall_thinking_effort-max
kimi-harness items entry --service-access "$ACCESS" --parameter-source sheet \
  --item 精度验收-mmmu-pro_thinking_effort-max
kimi-harness items entry --service-access "$ACCESS" --parameter-source kvv \
  --item 精度验收-beam-1m
```

The six Inspect AI rows use the vendor's `eval.py` in high or max mode,
streaming, temperature 1.0, top-p 0.95 and 50 connections. Kimi mode sends
both efforts at the same level. The command shows each dataset and scorer
through its task binding. The remote OCR and MMMU dataset snapshots require
independent version records. Local ToolCall and BEAM inputs are hash checked.

| Job | Sheet limit | Upstream recipe | Scoring |
|---|---:|---:|---|
| OCRBench | 16,384 | 16,384 × 1 epoch | OCR answer comparison |
| MMMU-Pro | 65,536 | 98,304 × 1 epoch | Ten-option answer comparison |
| ToolCall | 32,768 | 32,768 × 5 epochs | Stable2 data and native tool-call scorer |
| BEAM 1M | default, effort max | 65,536, effort omitted | Separate generation and judge |

The default `--parameter-source kvv` matches the script. `sheet` selects the
sheet cap for MMMU-Pro. BEAM's generator always sends a cap. Its sheet
entry stays blocked until the vendor clarifies the default. The upstream
recipe requires its own judge credentials and a fresh output directory.
Judge access is separate from endpoint access. The three additional externally
owned rows have no inferred executable command.

## Independent kimi-cli smoke

The separate smoke environment lives outside the checkout — the kimi-cli
`tests_ai/accuracy_smoke` suite on harbor with terminal-bench 2 tasks. It owns
the tasks, the agent, the container and the reward computation. This repository
only binds its own secret-safe service-access contract to the environment
variables that suite reads, through
[`examples/accuracy-launch.sh`](../examples/accuracy-launch.sh).

## What the external suite needs

| Variable | Source |
|---|---|
| `KIMI_VENDOR_BASE_URL` | access file `base_url` |
| `KIMI_VENDOR_API_KEY` | the environment variable named by `api_key_env` |
| `HARBOR_MODEL` | `kimi/` + access file `served_model` |
| `KIMI_MODEL_CAPABILITIES` | defaults to `thinking` |
| `KIMI_MODEL_THINKING_KEEP` | defaults to `all` (K3.1 preserve-thinking) |

`KIMI_VENDOR_INFER_ID` is irrelevant to a direct deployment: it exists to carry
an `X-Infer-ID` header on a routed upstream and must stay empty here.

The last two variables are not cosmetic. kimi-cli sends
`thinking={type:enabled, keep:all}` only when the model advertises a thinking
capability and `KIMI_MODEL_THINKING_KEEP` is set; without both, the agent
requests `thinking.type=disabled` and the run measures a different contract from
the one this repository gates.

## Moving from the K3 run to K3.1

The K3-era smoke snapshot hardcoded a base URL, an inline API key and
`VLLM_MODEL_ID=kimi-k26`. For K3.1 the only intended differences are:

- the endpoint and model id come from the access file, not from the script;
- `HARBOR_MODEL` resolves to `kimi/<served_model>` for the K31 deployment;
- preserve-thinking stays on, so the suite exercises `thinking.keep=all`.

Do not fork the suite's task list or reward logic into this repository. If a
case here and a task there disagree, they measure different things.
