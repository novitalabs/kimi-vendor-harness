# Reviewing an acceptance run

The v1 reviewer works on saved files. It reads no endpoint credential, sends
no inference request and never overwrites the stored verdicts. Use a new
output path for every review. Run the commands from the harness checkout.

## Choose the decision

```bash
kimi-harness report --run-dir "$RUN" --out "$WORK/review.json"
kimi-harness report --run-dir "$RUN" --gate e2e --failure-dir "$WORK/findings"
kimi-harness report --run-dir "$RUN" --gate engineering --format markdown
kimi-harness report --run-dir "$RUN" --gate acceptance
```

| Gate | Question | What can withhold a pass |
|---|---|---|
| `review` (default) | What did the recorded wire run and any supplied checks show? | HTTP failures, incomplete joins and recomputed verification results. Read the other gates for coverage. |
| [`e2e`](end-to-end.md) | Did the selected HTTP assertions pass? | Failed, inconclusive or unexecuted units, service or runner failures, a declared loopback or only observations. |
| `engineering` | Do all mandatory engineering requirements have passing evidence on this deployment? | Missing or partial rows, unconfirmed runtime, missing measurements, diagnostic evidence and unresolved routes. |
| `acceptance` | Are the engineering gate and all mandatory external obligations satisfied? | Any engineering blocker or absent, partial, blocked or failed external result. |

Each command emits a [run review](../schemas/run-review.schema.json).
`gate` identifies the decision behind `status`. Exit 0 means this gate
passed, exit 1 means a failure and exit 2 indicates missing evidence,
invalid input, a service stop or an observation without a pass. Inspect
`kind` as well. A contradictory archive returns an error. A failed
verification can coexist with complete evidence. The original
`wire_status` stays visible. An existing service or execution failure
cannot be promoted by changing the gate.

Read `declared_target` for public labels from the frozen plan. Only
`deployment` describes independent snapshot evidence. The `acceptance`
object keeps the following scopes separate.

- `items` shows every original verdict, reviewed verdict and evidence
  basis. `selected_status` covers explicitly requested requirements. A
  selection by tag or case can have no named requirements.
- `engineering_status` includes every mandatory wire row. Its scope
  includes unselected rows and gaps. `official_suite_status` covers
  mandatory KVV entries. `external_status` also includes other external
  jobs. The harness only relays their recorded results. A vendor tally
  cannot establish another row or certify the deployment.
- `deployment_identity_status`, `source_link`, `gateway_status`,
  `evidence_status` and `model_input_status` describe different checks.
  `blockers` lists mandatory rows without a pass. `evidence_gaps` names
  other missing prerequisites.
- `measurements` counts unique required fields per eligible HTTP receipt.
  A field shared by several requirements counts once for that receipt.
  Repetitions and streaming variants each need their own measurements.
  `known: false` means the archive has no frozen list or checked engine
  import. Treat its counts as unknown. `by_field` counts missing values.
  `reasons` counts affected requests. A missing trace cannot remove a
  request from the denominator or authorize a fuzzy match.
- `diagnostic` identifies synthetic inputs. Same-producer observations
  can make a diagnostic fail. They cannot certify a deployment. A
  measurement can complete a partial wire requirement only with a
  recomputed `model_input` check, matched engine and gateway evidence,
  and a consistent deployment. A verified HTTP failure is retained.

A full engineering pass is currently withheld by the K3.1 registry gaps.
Keep the official rows and their mandatory flags unchanged until the
[registry procedure](requirements-update.md) establishes a reviewed route
for each missing check.

## Bind a review to evidence

```bash
inputs=(--run-dir "$RUN" --gateway-evidence "$GATEWAY"
        --engine-evidence "$ENGINE" --thinking-verification "$THINKING"
        --expect-cluster "$CLUSTER" --deployment-evidence "$DEPLOYMENT"
        --platform-evidence "$PLATFORM")

kimi-harness report "${inputs[@]}" --gate engineering --out "$WORK/engineering.json"
kimi-harness report "${inputs[@]}" --gate engineering --format markdown \
  --out "$WORK/engineering.md"
```

Use Bash for the array example. Omit unavailable optional inputs from
both the review and any later retest. An incomplete review is still useful.
For a current Kimi plan, an engine import triggers thinking verification
even if no precomputed `$THINKING` is supplied. A saved verification must
match the recomputed result. For a standalone observation file, pass
`--observations "$OBSERVATIONS"` in place of the engine import. A standalone
summary without its measurements is `reference_only`, as is a historical
verification that needs another producer. The reviewer checks consistency
where possible and keeps these separate from verified acceptance decisions.

Use [gateway import](gateway-evidence.md) and [engine import](engine-evidence.md)
for upstream evidence. Both additional exports below are narrow JSON
projections produced by the operator. Raw prompts, keys, log text and
token arrays are excluded. Schemas reject extra fields. Digests detect
inconsistency. They do not authenticate the person or system supplying a
file. Retain the source artifacts and their access controls separately.

### Deployment snapshots

Read the [deployment schema](../schemas/deployment-evidence.schema.json).
Set `kind=deployment_evidence`, `schema_version=1`, `source=platform` for
trusted observations or `source=loopback` for synthetic fixtures.
Bind the frozen `plan_sha256`, the exact `report.json` file digest
(`report_sha256`), `cluster`, `served_model`, `deployment_id` and
`runtime_id`. Use the served alias at the client boundary and the actual
image digest for runtime identity. The captured upstream model may be a
different alias and is checked against the gateway separately.

- Declare `expected_replicas` as an object with either `engine` or both
  `prefill` and `decode` counts. Record each engine pod's `role`, `uid`
  and observed `image_digest` in `before.replicas` and `after.replicas`.
  The digest must equal the digest part of the runtime ID. Include
  `manifest_version`, `image_tag` and offset-aware `observed_at` timestamps.
  The two samples must bracket every timed request. Missing request
  timing leaves the deployment unconfirmed. The samples detect observable
  changes between snapshots. They cannot exclude a transient change in between.
- Include model, tokenizer, template and routing artifact hashes when
  available. A changed replica, digest, manifest, tag or supplied artifact
  invalidates the join. Array ordering is immaterial.
- Optional `build` associates that image with a repository, full revision,
  binary SHA-256 and provenance SHA-256. It must agree with any declared
  source pins and the engine capture. `source_link: provided` records
  operator-supplied linkage. Independent build attestation verification
  remains with the operator. A stable image without this export can
  establish digest-level identity while source linkage stays unconfirmed.

### Supplemental platform records

The [platform schema](../schemas/platform-evidence.schema.json) describes
`kind=platform_evidence` for K3.1. Supply the same run, runtime, cluster
and served model identifiers, `source`, a canonical normalized gateway
digest (`gateway_sha256`) and the external artifact SHA-256. Each record
must have a unique response trace, client request hash, final attempt and
a unique upstream completion or request ID. For a given request, put all
the available observations in one record. The examples below use symbolic
field names. See the [offline fixtures](../tests/unit/test_platform_evidence.py)
for exact synthetic shapes.

| Row | Additional record fields | What the reviewer checks |
|---|---|---|
| 工程验收5 | `otel` | Matching nonzero gateway and server trace IDs, distinct span IDs and the observed direct parent link. A response header alone cannot establish propagation. |
| 工程验收6 | `usage` and a top-level `metering_models` mapping | Unique IDs for text chat, image chat, text claw and image claw. The request modality and the exported model category must agree. Input and output counts must agree across the raw HTTP body, gateway and metering record. The platform supplies chat versus claw classification. |
| 工程验收44 | `finish_reason` | Replay the recorded JSON or SSE body and check the declared extended ending against the selected protocol. A missing terminal event stays missing. Never trigger a production error to populate a fixture. |

The output reports observed spans, usage totals by category and the
missing categories or endings. These observations supplement the registry.
A complete sample set cannot change its coverage classification. Do not
generalize sampled billing totals to a whole account or period.

## Plan a retest without traffic

```bash
kimi-harness plan --retest-from-review "$WORK/engineering.json" \
  "${inputs[@]}" --repeat 1 --out "$WORK/retest.json"
```

The reviewer rebuilds the supplied JSON from the original run and evidence
before selecting any case. `evidence_sha256` binds the normalized inputs
even when their summary counts agree. An observations file is bound by
its exact file digest in the recomputed thinking result. A changed result, missing input, service stop
or incompatible contract blocks planning. Use the exact evidence set from
the original review. Omit `--gate` from the plan command. It is read from
the archived review.

`acceptance.retest` separates whole HTTP cases, mismatched model-input
cases, cases needing more existing evidence and external jobs. For an
`e2e` review the plan selects failed or unfinished wire cases only.
Other gates also include supported measurement mismatches. Each selected
case keeps all steps and modes. Reuse the same `--epp-evidence` and
`--rust-logs` inputs if the review used them. Missing evidence alone
does not create a request. Check the external job in its own suite.
An empty retest returns `retest_empty`. Synthetic reviews can only produce
unbound plans. For eligible real reviews, add the target and reviewed
limits to generate a new bound plan. Always review the new scope and cost.
A recomputed mismatch can still warrant a retest when deployment evidence
is incomplete. In that case the corresponding requirement remains unverified.
A selected retest cannot establish a full-row repair if other required
witnesses were omitted.
