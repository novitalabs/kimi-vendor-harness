# Review archived v1 runs and gateway evidence

Both commands operate on saved files. No credentials, service connection,
log API or re-execution are required. Keep the complete original run
directory. A standalone report cannot supply receipt hashes or traces.

For optional EPP lifecycle and Rust completion events, see
[correlating existing IDs](end-to-end.md#add-existing-routing-evidence-when-available).
Those logs add diagnostic context without changing the recorded HTTP verdict.

## Review an endpoint run

```bash
kimi-harness report --run-dir "$RUN"
kimi-harness report --run-dir "$RUN" --format markdown
```

The reader checks the v1 plan seal, contract, target, coordinates, receipt
digests, request templates, bindings and recorded results. It retains the
endpoint verdict. It can read a prior v1 run even when its producer differs
from the installed CLI. Use the original producer to evaluate the raw replies
again with `items verify-thinking`. If redaction prevents a body hash from
being checked, the review stops. Digests detect drift. They cannot establish
who wrote a report or prove which engine served a request.

## Import a Fusion extract

Prepare a **redacted** JSON export for the traces in this run. Use one
record per request attempt from RequestDone. Optional request body keys
may come from the matching outbound log. Exclude raw request headers,
messages, error text and secrets. Supply all attempts for each included
trace. This example is synthetic.

```json
{
  "records": [
    {"trace_id":"example-a","attempt":1,"client_status":null,
     "upstream_status":503,"inference_cluster_id":"example","upstream_request_id":"try-1"},
    {"trace_id":"example-a","attempt":2,"client_status":200,
     "upstream_status":200,"inference_cluster_id":"example","upstream_request_id":"try-2",
     "input_tokens":22,"output_tokens":7,"request_body_keys":["model","messages"]},
    {"trace_id":"example-b","attempt":0,"client_status":400,"upstream_status":null}
  ],
  "error_rewrites":[{"trace_id":"example-b"}]
}
```

```bash
kimi-harness gateway import --run-dir "$RUN" --fusion "$EXTRACT" \
  --trace-header x-trace-id --out "$NORMALIZED"
kimi-harness report --run-dir "$RUN" --gateway-evidence "$NORMALIZED" \
  --expect-cluster "$CLUSTER" --format markdown --out "$REVIEW"
```

Use fresh output paths. The commands also write to stdout. They refuse to
overwrite files. A complete import returns `ready` and exits 0. Missing
traces produce an `incomplete` import with exit 2. The partial file can
still be reviewed. An invalid join returns an error object and exits 2.
An archived failed run retains exit 1 even when the import succeeded.

- Use a unique trace from an allowlisted response header. Choose
  `x-trace-id`, `x-request-id`, `x-msh-trace-id` or `x-moongate-request-id`.
- Attempt 0 represents a gateway-only response. Otherwise attempts
  start at 1 and are consecutive. Only the last carries a client status.
  Counts distinguish client requests, distinct upstream traces and attempts.
- The reader checks the final status and available usage counters against
  the recorded HTTP receipt. If a source supplies an ordinal or client
  request digest, it must agree. The importer binds each record to the
  client's canonical request digest. This digest identifies the request
  before any gateway rewrite.
- `--expect-cluster` requires every recorded upstream attempt to identify
  that cluster. Without it, the report lists observed clusters. Neither
  mode assumes the route from the model alias.
- `error_rewritten` means the extract records a rewrite on this trace.
  An outbound effort field can change again at the frontend. Neither
  an error rewrite nor a gateway parameter changes a wire result or counts
  as an engine observation.

## Other gateways and combined views

Adapters may produce [gateway_evidence](../schemas/gateway-evidence.schema.json)
directly. Bind the normalized file to `plan_sha256`, the SHA-256 of the exact
`report.json` bytes, and the response trace and client request digest from
each receipt. Provide a stable `source` identifier. The review recomputes
the join and checks the stated completeness. Only allowlisted fields
belong in normalized evidence.

To include an existing [thinking verification](thinking-verification.md)
in a review, supply `--thinking-verification "$THINKING"`. The view checks
its contract, plan, wire rows and per-request trace and hash references.
A same-producer wire result is recomputed. For measured results, pass
`--observations` or the linked engine and gateway files so the reviewer can
rebuild the verification. An unverified standalone result is labeled
`reference_only` and cannot decide acceptance. Synthetic observations are
labeled loopback. No model input is inferred from the gateway. See
[acceptance review](acceptance-review.md) for the strict gates.

The [run review](../schemas/run-review.schema.json) includes
`wire_status`, scope counts, problem codes and affected units, service
stop details, and usage totals for receipts with reported counters.
`summary.requested` comes from the frozen selection. On earlier v1 runs
without selection metadata, an explicitly supplied thinking report
identifies the requested focus. A tag-only plan can have no named item
scope while still touching many items.

## Engine-side joins

Include `upstream_model` and a unique `upstream_completion_id` or
`upstream_request_id` on the final successful attempt. If available, add
`upstream_request_sha256` for the canonical post-rewrite JSON. The client
receipt hash continues to describe the body before the gateway. When the
outbound digest is supplied the engine capture must include the same
`ingress_sha256`. See [engine evidence](engine-evidence.md) for the
independent normalization, rendering and sampling measurements. A PD
proxy can modify the body. Preserve the mismatch and collect separate
hop receipts. Only [synthetic PD trials](engine-evidence.md#synthetic-pd-routing)
can supply a rewritten route to the current importer.
