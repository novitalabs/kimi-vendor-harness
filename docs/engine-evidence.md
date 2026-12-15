# K3.1 frontend replay and runtime evidence

Use the Rust frontend to diagnose how source code handles a specific JSON
request. Use independently captured model inputs to establish what happened
to an actual request. Both routes are offline. Only the second route can
supply measurements to `items verify-thinking`.

| Input | Command | Result |
|---|---|---|
| Trusted local Rust adapter and a bound plan or archived run | `engine replay` | `engine_replay`, explicitly marked `source_replay` |
| HTTP receipts and a normalized Fusion export | `engine import` without a capture | Missing fields and lookup keys by request |
| The same inputs and a redacted runtime capture | `engine import --capture` | Rechecked `engine_evidence` for the final successful upstream attempts |
| Same-producer plan, receipts, Fusion and engine evidence | `items verify-thinking` | Separate combined check with the original wire verdict retained |

## 1. Build the optional Rust adapter

The [builder](../examples/vllm-k31/build.py) uses a local Git object, a full
commit, and cached locked dependencies. It archives the Rust subtree into
a fresh temporary directory and appends a test-only child module to the
chat-completions route in that copy. It leaves the source repository intact.
Only build and run trusted local code. Use a separate Linux build environment
without endpoint credentials. Supply new output paths outside both checkouts.

```bash
export REVISION=d9627859c9fbc72784715c99743a791f5f9ac04c
export RUSTUP_TOOLCHAIN=1.97.1
export CARGO_TARGET_DIR="$WORK/cargo-target"
export CARGO_BUILD_JOBS=8
python examples/vllm-k31/build.py --repo "$ENGINE_REPO" \
  --revision "$REVISION" --out "$WORK/frontend"
ADAPTER="$WORK/frontend/adapter"
kimi-harness component run --boundary thinking --adapter "$ADAPTER"
```

This integration was exercised with
[novitalabs/vllm-int release/k31 at d962785](https://github.com/novitalabs/vllm-int/commit/d9627859c9fbc72784715c99743a791f5f9ac04c).
Record the Rust tree, Cargo.lock digest, adapter source and binary digests in
`$WORK/frontend/manifest.json`. Keep these separate from the deployed OCI
digest. An image tag alone cannot link that binary to the tested commit.

The [probe](../examples/vllm-k31/probe.rs) runs Axum deserialization, tool
validation, request preparation, the K3.1 renderer, and text sampling
lowering. It observes the keep key in the prepared template options, before
rendering. The effort is read from the internal system control segment and the
channel from the final structural tag. Text supplied by the caller is encoded
as ordinary bytes. Empty history tags do not count toward `history_nonempty`.
No prompt text, generated reasoning or raw error messages are emitted.

The probe uses the upstream byte test tokenizer, empty generation hints,
test sampling limits and a per-request served alias. It cannot prove checkpoint
token counts, actual model defaults, LoRA routing, multimodal preprocessing,
generation, or the behavior of a deployed binary. It never fetches images.
The engine's K3 compatibility switch depends on the selected model string.
Keep the real model alias in the input.

## 2. Run the frontend against a reviewed input

```bash
kimi-harness engine replay --plan "$PLAN" --adapter "$ADAPTER" \
  --revision "$REVISION" --out "$WORK/planned-replay.json"
kimi-harness engine replay --run-dir "$RUN" --gateway-evidence "$GATEWAY" \
  --adapter "$ADAPTER" --revision "$REVISION" --out "$WORK/saved-replay.json"
```

Use `--plan` for a current bound plan. For an archived v1 run the reader
checks receipt digests, coordinates, target, trace and original client JSON.
Only the selected thinking witnesses are submitted. The adapter receives the
request and a correlation ID. It never receives a golden. Redacted requests
whose original body cannot be sent verbatim are refused.

The input is always the client body. Fusion evidence is joined for comparison.
Absent outbound fields remain unknown. Compare `client`, `gateway`,
`frontend.observed`, `expected_http`, `admission` and `wire_status` separately.
A prepared request has not generated an HTTP response. A rejection without the
required field path remains unattributed. The comparison uses the current model
checks and records both the input and comparison contract identities.
A measurement mismatch or unexpected rejection exits 1. An unresolved check
or ambiguous admission exits 2. Exit 0 indicates a ready diagnostic.
No source replay can be used as an engine capture.

## 3. Identify measurements for an actual run

Keep the original v1 run directory, a known `runtime_id` and the
[normalized Fusion export](gateway-evidence.md). Include a full
`source_targets[].commit` for `novitalabs/vllm-int` in the target when it has
been established independently. The importer checks it when present.
`revision_pinned: false` means the operator-supplied source revision could
not be checked against the target. The runtime identity must match exactly.

```bash
kimi-harness engine import --run-dir "$RUN" --gateway-evidence "$GATEWAY" \
  --expect-cluster "$CLUSTER" --out "$WORK/needed.json"
```

Without a capture the result is incomplete. `records` identifies successful
or observation-only wire units that require model-side measurements. Each
record has the receipt ordinal, trace, required fields, client controls,
canonical request hash and the final eligible gateway identifiers.
Every eligible HTTP receipt remains in the denominator even if the
response has no usable trace. For a missing trace, the row retains its
request ordinal and a null `trace_id`. No measurement can bind to that
row. The `missing_reason` distinguishes missing traces, gateway events,
unsuccessful upstream attempts, missing or ambiguous identifiers, missing
models, absent captures and partial field sets. Use `report` to view
`acceptance.measurements.by_field` and `reasons`. A count of fields and
a count of requests use different units.

Gateway-only responses, rejected requests and earlier attempts cannot supply
measurements. Never backfill values from the client, gateway, source replay,
expected controls or model self-reports.

## 4. Capture at the processing boundaries

Use the deployment owner's trusted, redacted instrumentation export. The
harness does not install a logger, change the service or fetch production
logs. Ordinary completion logs do not contain all the fields below.

| Field | Where to record it |
|---|---|
| `upstream_completion_id` or `upstream_request_id`, attempt, model | Exact final upstream identity from the serving trace. Preserve prefixes. |
| `engine_request_id` | Independent unique engine identifier for the same request |
| `ingress` | Optional complete projection of allowed controls at frontend ingress. Omit the entire field when unavailable. |
| `ingress_sha256` | Canonical engine input body digest. Required to match when Fusion includes `upstream_request_sha256`. The client request digest can differ. |
| `observed.normalized_keep` | Normalization output before rendering. Measured absent is `{"present":false}`, explicit null is `{"present":true,"value":null}`. |
| `observed.rendered_channel`, `observed.rendered_effort` | Actual final generation channel and internal effort instruction. Use null for a measured absence of a tier. |
| Temperature, top-p and penalties | Effective sampler values after model and server defaults |
| `observed.n` | Resolved number of generated candidates |
| `frontend` | Optional normalized and fallback efforts, count of nonempty history reasoning blocks and resolved max tokens |

Follow [engine-capture.schema.json](../schemas/engine-capture.schema.json).
Use `source: model_input` only for measurements at the actual runtime. The
following fragment illustrates a synthetic record. Use the full plan and
report digests from the lookup file in a real export.

```json
{
  "schema_version": 1,
  "kind": "engine_capture",
  "source": "loopback",
  "runtime_id": "synthetic",
  "revision": "d9627859c9fbc72784715c99743a791f5f9ac04c",
  "plan_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "report_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "records": [{
    "engine_request_id": "fixture-1",
    "upstream_completion_id": "chatcmpl-fixture-1",
    "attempt": 2,
    "model": "fixture-kimi-k3.1",
    "ingress": {"thinking": {"type": "enabled", "effort": "low"}, "reasoning_effort": "high"},
    "observed": {"normalized_keep": {"present": true, "value": "all"},
                 "rendered_channel": "think", "rendered_effort": "low"}
  }]
}
```

Export only events from the lookup set. Missing events and unobserved fields
remain incomplete. Duplicate IDs, conflicting references, nonfinal attempts,
wrong models, runtime or hash mismatches and extra raw fields are rejected.
A trace or client request digest supplied by the exporter must agree with
its linked HTTP receipt. The capture digest covers canonical JSON. Digests
detect drift and do not authenticate the exporter.

## 5. Import, verify and review

```bash
kimi-harness engine import --run-dir "$RUN" --gateway-evidence "$GATEWAY" \
  --capture "$CAPTURE" --expect-cluster "$CLUSTER" --out "$WORK/engine.json"
kimi-harness items verify-thinking --run-dir "$RUN" --gateway-evidence "$GATEWAY" \
  --engine-evidence "$WORK/engine.json" > "$WORK/thinking.json"
kimi-harness report --run-dir "$RUN" --gateway-evidence "$GATEWAY" \
  --engine-evidence "$WORK/engine.json" --thinking-verification "$WORK/thinking.json" \
  --format markdown --out "$WORK/review.md"
```

`ready` on import means all required measurements are present. Check the
independent verification verdict to learn whether they satisfy the contract.
The report rechecks the observation join and the computed verification.
Pass the original gateway and engine evidence together. A previous producer's
archive remains available for inspection. Replaying a formal verification
requires the same producer and the original frozen files.

## Synthetic exercise

Run this only with the trusted adapter built above. It binds to 127.0.0.1,
observes each of the 39 requests through the Rust preparation path and uses
fixture completions. No model or external endpoint is required.

```bash
python examples/vllm-k31/loopback.py --adapter "$ADAPTER" \
  --revision "$REVISION" --out "$WORK/loopback"
```

Inspect `engine.json`, `thinking.json` and `review.md` in the output
directory. The exercise retains all mismatches and labels the capture
`loopback`. Script completion only establishes that the diagnostic flow ran.


## Synthetic PD routing

The optional `records[].routing` field in the
[capture schema](../schemas/engine-capture.schema.json) exercises
`loopback` fixtures only. Use `pd` with an ordered list of prefill attempts
or `skip_prefill` with an empty list. A direct request has no routing block.
The gateway attempt and the proxy's prefill attempts have independent
numbering. The last prefill must succeed. Only that attempt may supply
control observations, and they must agree with all corresponding measured
Decode controls.

The synthetic proxy ingress digest matches the gateway outbound digest.
Each dispatched digest must match the corresponding engine ingress.
The successful decode digest and engine ID match the main event. The
replicas may share an external ID but must agree on runtime identity.
The [offline test](../tests/integration/test_thinking_verification.py)
covers retry, prefill bypass, body changes, inconsistent controls and
duplicate successes. No production capture may use the fixture extension.
The direct digest check for `model_input` remains mandatory when an
outbound digest is present.
