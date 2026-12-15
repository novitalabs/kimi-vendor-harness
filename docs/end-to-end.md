# From a recorded endpoint run to a reproducible failure

Use this workflow to check what a client could verify and give a developer a
specific case to reproduce. It requires an existing v1 plan, report and
receipts. Everything on this page runs offline. No new request header, live
log client, inference change or background collector is required.

## Decide the selected HTTP behavior

```bash
kimi-harness report --run-dir "$RUN" --gate e2e \
  --out "$WORK/behavior.json" --failure-dir "$WORK/findings"
```

Use new paths for both outputs. Read the files even when the process exits
1 or 2. Inspect `kind` first to distinguish a review from an input error.

| Result | Meaning |
|---|---|
| `passed` · 0 | At least one assertion passed. All selected assertion units passed across modes, turns and repeats. Successful observation-only units are listed separately. |
| `failed` · 1 | A checked expectation failed. A server crash on an invalid-input test can fail robustness while the investigation still belongs with service operations. |
| `observed` · 2 | Successful observations alone supply no pass. |
| `incomplete` · 2 | An inconclusive response, unsupported requirement, unexecuted unit, empty selection or declared loopback prevents a pass. |
| `service_invalid` or `execution_invalid` · 2 | The service or runner could not support this decision. Review the stop reason before planning a retest. |

The [review](../schemas/run-review.schema.json) retains `wire_status` and the
[formal decisions](acceptance-review.md). `e2e.status` and
`acceptance.e2e_status` cover the selected client assertions.
`e2e.items` reports HTTP witnesses per requirement, including shared cases with
separately scoped assertions. An unselected row reads `not_run`. Missing
witnesses prevent an item pass. `e2e.uncovered` lists mandatory gaps. A
successful subset can leave mandatory engineering or external work open.

For instance, a thinking case can reproduce all five numbers and use the
expected prompt tokens. Its HTTP assertions can pass while the presence of
`keep` in the prepared request remains unknown. Compare a pinned
[frontend replay](engine-evidence.md) during development. Only independent
[same-request measurements](thinking-verification.md) can settle internal
checks in the runtime evidence path. Keep the native vendor suites separate.

## Add existing routing evidence when available

```bash
kimi-harness report --run-dir "$RUN" --gate e2e \
  --gateway-evidence "$GATEWAY" --expect-cluster "$CLUSTER" \
  --epp-evidence "$EPP" --rust-logs "$RUST_JSONL" \
  --out "$WORK/correlated.json" --failure-dir "$WORK/correlated-findings"
```

Use a [normalized gateway export](gateway-evidence.md). Both log options are
optional and each requires that export. Keep exports private. The join starts
at a unique saved response trace, checks the request digest and the attempt
sequence, and uses the final successful upstream completion ID. Client and
upstream HTTP status must both be 200 for a log join. Gateway-local failures
and upstream rejections still have routing context. Missing or ambiguous IDs
remain visible. A missing log cannot change an HTTP assertion. Contradictory
evidence is an input error.

- `--epp-evidence` accepts one JSON object. Use `id_format: "completion_id"`
  for full IDs. The legacy llm-d form uses `"bare"` by default and constructs
  exactly `chatcmpl-<id>`. An explicit false `full_id_sequence_checked` is
  rejected. The receipt ordinal, all three events in order and the routed
  model must agree. No substring or time matching is used.
- `--rust-logs` accepts one JSON event per line. Only completion events with
  the full `fields.request_id` are considered. Retain `fields.model` and the
  existing `fields.engine_request_id` when present. A log exporter may add
  `cluster`, `pod_uid` and `role` at the top level. Preserve individual
  prefill events. Multiple decode legs, inconsistent roles on one pod or an
  internal ID shared across requests remain ambiguous. Missing, prefill-only
  and external-ID-only results are counted separately. No raw event, prompt,
  generated text or token array is copied to the review.

A minimal full-ID EPP export and its matching Rust event follow. The IDs
and model are examples. The JSONL file contains just the second object.

```json
{"id_format":"completion_id","rows":[{"ordinal":1,"id":"chatcmpl-example","events":[
  {"action":"EPP received request"},
  {"action":"EPP sent request body response(s) to proxy","target":"served-model"},
  {"action":"EPP sent response body back to proxy"}
]}]}
```

```json
{"message":"chat completion finished","role":"decode","pod_uid":"pod-a","fields":{"request_id":"chatcmpl-example","engine_request_id":"engine-7","model":"served-model"}}
```

## Hand off the finding and verify the repair

Start with `summary.md`. Each row links to an ordinal directory containing
the original producer identity, fixture locator, related ordinals, selected
controls, response counts, checks, outcome, routing and deployment evidence.
The [v1 index](../schemas/failure-bundle.schema.json) is written last and
covers every other file with SHA-256. A missing index indicates an incomplete
export. Share the minimum needed with an authorized developer. Even redacted
files can contain internal identifiers.

- Read `expected.json` against `actual.json`. Use the frozen document revision
  and the source-conflict table in the review. A rejection whose cause cannot
  be identified stays inconclusive. A gateway rewrite or component suggestion
  points to the next check and does not establish cause.
- `reproduction.md` previews the complete case using the original producer.
  Use the restricted receipt to verify the original parameters and prior
  turns. A redacted projection alone cannot reconstruct a prompt. Check the
  plan, target and fixtures before replaying against a test instance.
- For a [review-bound retest](acceptance-review.md#plan-a-retest-without-traffic)
  supply every original evidence input, including both log files if used.
  An `e2e` retest selects wire findings only. Other gates can include
  independently recomputed measurement mismatches. Missing measurements alone
  create no extra tests. Compare the same modes and repeats, and preserve
  untested cases in the comparison.
