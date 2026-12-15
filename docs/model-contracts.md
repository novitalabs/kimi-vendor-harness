# Model contracts and serving targets in kimi-vendor-harness v1

A model contract is the reviewed set of obligations for a specific model
release. A target describes where that release is served. Changing the
engine, build or gateway should leave the acceptance criteria intact.

The only reviewed model contract in v1 is [Kimi K3.1-Pro](../profiles/kimi-k31-pro.yaml).
The [isolation tests](../tests/integration/test_contract_boundaries.py) create
synthetic contracts in temporary directories. They exercise extension points
without claiming support for another product.

## How a run is assembled

```mermaid
flowchart TB
    P["Model contract · profiles/&lt;key&gt;.yaml"] --> Q["Requirements and provenance"]
    P --> G["Test groups"]
    G --> B
    P --> C["Registered case files"]
    P --> W["Wire protocol"]
    Q --> B["Resolve witnesses and compile steps"]
    C --> B
    W --> B
    T["Serving target · route, engine, build"] --> B
    B --> F["Bound plan · unit and input digests"]
    F --> H["HTTP execution"]
    H --> E["Redacted per-request evidence"]
    E --> R["Endpoint report · per-case and per-item verdicts"]
    P --> V["Component vectors"]
    V --> A["Local adapter"]
    A --> O["Component report"]
    P --> S["Registered external suites"]
    T --> S
    S -->|Matching saved suite report| R
    E --> M["Same-request verification"]
    R --> M
    I["Independent model-input observations"] --> M
    R --> D["Compare runs"]
    E --> O1["Offline review"]
    G1["Gateway attempts"] --> O1
    R --> O1
    M --> O1
```

The component adapter and official suite are independent evidence sources.
A component pass cannot certify an endpoint. The [thinking verifier](thinking-verification.md)
retains the wire verdict and can issue a separate combined decision only for
the declared group and correctly matched request observations.

## Test groups

`kimi-harness contracts` shows each profile's groups. A `group:` expands to
the union of its selectors. Group members can use case selectors and `item:`
selectors. Nested groups are rejected. Each filter intersects the previous
selection with a whole union. Exclusions subtract cases. Groups are scoped
to the selected model and never select an external suite.

| K3.1 group | Purpose |
|---|---|
| `smoke`, `regression` | Basic wire checks and known regressions |
| `thinking` | All ten `thinking_items`, including the tool stream and multi-candidate probe |
| `sampling` | Limits, candidate count and sampling parameters |
| `streaming-p0`, `streaming-p1` | The corresponding official stream rows |
| `tool-calling`, `structured-output` | Tools, tool history, choice and response formats |
| `usage`, `multimodal` | Usage reporting and media handling |
| `attachments`, `attachment-source`, `attachment-redacted` | All 37 attachment requests, the 32 matching source JSON except model, or the five with sanitized messages |
| `engineering` | All engineering rows with available witnesses, including opt-in cases |

The Kimi profile derives `group:thinking` from `thinking_items`. Keep a single
definition. The plan's `selection` records the requested selectors and
requirement IDs, even when filters narrow the set of witnesses.
Rows without witnesses remain visible in the coverage report.

### Output accounting

`contract.usage_policy` specifies the expected default limit and the meaning
of completion counts. The K3.1 default of 131072 is used only to estimate
a request that intentionally omits its output limit. The current engineering
selection has two such requests, the cap probe and OpenClaw line 0. A short successful
reply cannot verify the default. Engineering row 2 remains partial.

For `pending_channel_prefix`, a length-limited reply with only reasoning,
a reasoning counter equal to the requested limit, and a larger completion
count leaves the actual generation length unproven. The runner records
`generation_cap_unconfirmed` and keeps the original usage. Other over-limit
counts still fail. Generic protocols use the strict generated-token policy.

## Identities

| Question | Fields and owner |
|---|---|
| Which product is under test? | The profile key, vendor, family and release identify the model. A new release gets a distinct key if both versions must coexist. |
| Which obligations apply? | The contract revision and digest pin the profile, provenance, document index and requirement registries. A contract revision is maintained here and may change independently of the checkpoint. |
| Which interface is used? | `authority.stream_protocol` selects a [reviewed implementation](../src/novita_self_test/protocols.py). Its dialect controls field compilation. |
| What was executed? | The plan freezes selected cases, fixtures, parameters, tool bindings, execution limits, producer and target. Case identity includes the scenario and its input and assertion definitions. |
| Which instance answered? | [Service access](../cases/service-access.example.json) records the route alias, declared engine, version, gateway, deployment and runtime. Independently verify the deployment and collect traces for real acceptance. |

`model_family` in a service-access file is the historical name of the
**profile key**. It must agree with an explicit `--model`. The CLI can resolve
a key from that file. Unbound discovery defaults to `kimi-k31-pro`.
`served_model` is the literal value sent to the server. Never infer the contract
from that string. A gateway can rewrite it before inference.

`engine`, `engine_version` and `gateway` are optional target labels.
`engine_version` requires `engine`. The labels change the frozen target,
never the required feature set, protocol or oracle. Credentials remain in the
environment. Use an immutable runtime id where available. A declared label
alone does not authenticate a build.

## What to change

### Another engine or deployment of an existing release

1. Retain the same profile, requirements, vectors and wire expectations.
2. Bind a separate plan to the new access file. Use a local JSONL adapter for
   any measured component boundaries. Only the adapter translates the
   engine's internal representation.
3. Inspect `target_delta` and the comparable unit transitions in `compare`.
   Two targets can share a contract while their plan hashes differ. Keep
   the same dialect and test specification when measuring a regression.

### A new release from an existing vendor

1. Start with an independent profile key. Record release and contract
   revision separately. Leave unsupported or unverified claims explicit.
2. Pin a source registry and `sources/requirements/<key>/index.yaml`.
   Follow the [registry procedure](requirements-update.md). Keep local row
   IDs stable within that contract. The contract scopes rows and cases.
3. Explicitly list applicable `contract.case_files`. The existing
   `eval/<stage>/cases.jsonl` layout works. Use
   `eval/<namespace>/<stage>/cases.jsonl` for isolated cases.
   Multiple releases may reference one file when **every** case in it applies.
   Split mixed files before sharing them. Keep each fixture in one place.
4. Bind only the reviewed component files, external suite names and model
   checks. A changed token convention or renderer needs new independent
   goldens. Mark the profile provisional until the authority and scope are known.

### A different model vendor

Use a vendor-specific key and provenance file. Register its requirements and
local cases, for example `text.reply` and `plain.echo`. A matching short id in
another vendor's catalog has no authority over this one.

The baseline `openai-chat-v1` supports a bounded Chat Completions subset.
It uses the same JSON and SSE transport, basic completion envelopes, public
text, tool and structured-output checks, and ordinary usage accounting.
Use `thinking_dialect: none`, an empty efforts mapping and an empty suite
list. The target can omit `think_mode` in this mode. Only the Kimi adapter
reads `KVV_TOKEN_PARAM`. `NVST_TOKEN_PARAM` remains the shared override
for unpinned cases. Kimi thinking controls,
special markers, detailed usage and Kimi stream assertions are rejected at
authoring time. Declare component vectors explicitly for applicable shared
boundaries, or use an empty mapping. New native protocols need code and
positive and negative fixtures before registration.

The Kimi adapter owns the K3.1 extensions. Kimi deployments still require
the correct `think_mode` in their access file. The literal and canonical
field rules in the [thinking guide](../knowledge/reasoning/README.md) still
apply. The five registered KVV suites preserve upstream pytest assertions
and grading. The focused thinking file is a subset of K3 features. External methods from another vendor stay external
until their runners and report contracts are implemented.

No profile imports arbitrary Python or starts a subprocess. Protocol names
are resolved from a fixed registry. The caller explicitly chooses a local
component adapter or an approved suite checkout.

## Offline preflight

```bash
kimi-harness contracts
MODEL=kimi-k31-pro
kimi-harness lint --model "$MODEL"
kimi-harness items validate --model "$MODEL"
kimi-harness plan --model "$MODEL" --select all --format summary
kimi-harness component list --model "$MODEL"
kimi-harness suite list --model "$MODEL"
```

A profile's `ready` state describes reviewed applicability. Check the
selected claims, unresolved rows and per-case budgets before service use.
A plan alone grants no permission to send traffic. Follow the
[execution guide](agent-use.md) for target binding and authorization.

## Compatibility and comparison

- The profile, plan and report share the [v1 file format baseline](agent-use.md#machine-output).
  The model release and contract revision retain their own identities.
- Frozen plans include the contract and target. Regenerate plans after
  an upgrade or a change of target. Overrides cannot change a frozen plan.
- Compare reports only within compatible contracts and dialects.
  Changes in a witness set or scenario cannot establish an item fix.
- A suite report must match the selected contract and declared target and
  be unique for its suite. Old unbound reports cannot be attached to new
  runs. The relay still checks the suite's own mode, exit, tally and
  comparability.
- All counts and test outcomes refer to a particular contract and run.
  Neither a passing loopback nor a model profile certifies vendor acceptance.
