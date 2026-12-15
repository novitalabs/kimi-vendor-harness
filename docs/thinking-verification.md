# Verify the K3.1 thinking requirements

In kimi-vendor-harness v1 this engineering check covers ten rows of
`kimi-k31-pro`. It pairs a
saved HTTP run with independent measurements taken **during that same run**.
It sends no traffic and never changes the saved endpoint verdicts.

Use [`report --gate e2e`](end-to-end.md) for selected HTTP assertions and
developer feedback. A prompt-length comparison cannot establish an internal
effort value or the presence of a normalized key. The [source replay](engine-evidence.md)
can check those details during development. Keep its results separate from
the same-request measurements below.

## Select the complete set

Run this preview from a checkout with the [harness environment](../README.md#install)
active. The numbers name official rows in the [requirements registry](../sources/requirements/kimi-k31-pro/).

```bash
kimi-harness plan --select group:thinking --max-requests 39 \
  --max-output-tokens 32967 --format summary
```

The group expands the profile's `thinking_items` in the same order as
the explicit item union (0, 1, 3, 10, 11, 12, 25, 38, 58 and 59).
At this revision one repetition costs 26 cases, 39 requests and at most 32,967
output tokens. The `n=2` probe counts once for traffic and twice for its
64-token completion cap. The ten rows include the required P1.7 boundary check and the
opt-in tool stream `共享-assemble-01`. The broad `tag:thinking` selection
also costs 39 requests, but misses the tool-stream and multi-candidate cases.
An equal budget says nothing about equal coverage.

For a future approved run, use the [plan and execution procedure](agent-use.md#freeze-a-plan)
with the selection above, the actual served model, `think_mode: kimi` and
an independently known runtime identifier in the access file. Keep
`--allow-opt-in` explicit when executing that plan. The plan, case definitions,
producer, target, repeats and observed requests must all match. Keep the
whole run directory. Its `report.json` alone is insufficient.
Each new result binds the redacted receipt bytes, including response
headers, via `evidence_sha256`. Preserve the files without reformatting.
Historical runs without that binding remain available to `compare`.

## Replay the saved HTTP evidence

Use the same harness revision. Set `RUN` to the directory that contains
`plan.json`, `report.json` and the individual unit receipts.

```bash
kimi-harness items verify-thinking --run-dir "$RUN" > "$RUN/thinking-wire.json"
```

With no measurements, an otherwise healthy run exits 2. The result identifies
which fields remain unproven. The following query prints request locators
and field names without exporting expected values, prompt text or responses.

```bash
jq '[.items[].checks[] | {trace_id,request_sha256,fields:(.expected|keys)}]
    | group_by(.trace_id,.request_sha256)
    | map({trace_id:.[0].trace_id,request_sha256:.[0].request_sha256,
           fields:([.[].fields[]]|unique)})' "$RUN/thinking-wire.json"
```

## Obtain independent observations

The [engine evidence flow](engine-evidence.md) links upstream identifiers to
Fusion attempts. Supply `--engine-evidence` and `--gateway-evidence` together
as an alternative to `--observations`. A source replay is ineligible. Include
both linked files again when attaching this verification to a saved report.

Use the captured response header to find the same request in the gateway
trace, then follow its upstream attempt to the model input. A gateway field
can be rewritten again by the frontend. Derive `rendered_channel` and
`rendered_effort` from the actual prompt. Inspect `normalized_keep` at the
normalization boundary before any renderer or parser can discard it.
Read sampling values from the effective generation settings. Leave any
unobserved field out. Never fill it from the request, the expected values,
the output length or the model's own description.

Make one file following the [observation schema](../schemas/thinking-observations.schema.json).
The example below shows one synthetic record. The identifiers only illustrate
the format.

```json
{
  "schema_version": 1,
  "kind": "thinking_observations",
  "source": "loopback",
  "runtime_id": "synthetic-test",
  "plan_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "trace_header": "x-trace-id",
  "observations": [
    {
      "trace_id": "example-trace-1",
      "request_sha256": "1111111111111111111111111111111111111111111111111111111111111111",
      "rendered_channel": "think",
      "rendered_effort": "high",
      "normalized_keep": {"present": true, "value": "all"},
      "temperature": 1.0,
      "top_p": 0.95,
      "presence_penalty": 0,
      "frequency_penalty": 0,
      "n": 1
    }
  ]
}
```

- Use `source=model_input` only for actual measurements. The verifier checks
  the recorded bindings. It cannot authenticate the capture process. A
  loopback result only tests the harness.
- Use the frozen plan digest and the observed runtime identifier. If the plan
  pins `runtime_id`, the file must match it. Keep one runtime per file.
- Use the digest of the **client request** from the receipt. It is the
  SHA-256 of the canonical JSON body before any gateway rewrite. The trace
  must also match the saved response. Digests detect drift and swapped files.
  They cannot establish the truth of user-supplied measurements.
  The default join header is `x-trace-id`.
  The schema also accepts `x-request-id`, `x-msh-trace-id` and
  `x-moongate-request-id` when the file names that header.
- Combine measurements for one trace in a single record. Each stream mode
  and repeat has its own trace, even when body hashes match. Include only
  records belonging to the selected thinking rows. Do not include raw logs.
- `{"present":false}` means the observer saw that the keep key was absent.
  `{"present":true,"value":null}` means the key existed with a null value.
  Omitting `normalized_keep` means the observer could not inspect it.
  When disabled, a measured absence of an effort instruction is expressed
  as `"rendered_effort":null`. Omitting the field leaves it unverified.
- Sampler floats use an absolute tolerance of 0.000001 for float32
  serialization. Candidate count, channel, effort and keep are exact.

## Read the combined result

```bash
kimi-harness items verify-thinking --run-dir "$RUN" \
  --observations "$OBSERVATIONS" > "$RUN/thinking-verification.json"
```

| Rows | Additional evidence |
|---|---|
| 1 | Default channel and temperature, plus three negative temperature probes on HTTP |
| 10 | Default and explicit rendering of enabled, disabled and the three tiers |
| 11 | Enabled temperature, top-p, both penalties and n, and disabled default temperature |
| 58 | Rendered tier in both conflict directions, fallback, all tiers and disabled controls |
| 59 | Keep presence and value for omitted object, omitted field, all and interleaved |
| 0, 3, 12, 25, 38 | The wire checks are replayed from the raw responses |

Read `items[].wire_verdict` alongside the combined `status`, per-request
`missing` and `mismatches`. A complete scoped pass exits 0. A failed
assertion exits 1. Missing evidence exits 2. A corrupt or unrelated file
returns a structured error and exits 2. `mandatory_status` includes all ten rows, including P1.7. Extra measurements cannot repair a failing wire result.
The umbrella feature row 9, other engineering requirements, vendor accuracy
and stress runs remain separate. Pass the original measurements to
[`report`](acceptance-review.md) to recompute a result. A diagnostic pass
can validate the integration while deployment acceptance remains incomplete.
Inspect the review's `thinking.mismatches` for ordinal, case, requirement
and field names.
